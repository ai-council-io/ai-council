# shellcheck shell=bash
# Steps both deploy paths run — scripts/deploy-stack.sh (git checkout) and the
# offline bundle's installer (fresh and upgrade) — kept in ONE file so neither path can
# drift from the other (ADR-094). The bundle ships this file as lib/stack-steps.sh.
#
# The shape this replaces (ADR-094): a connection step and .env backfills lived in two places
# with two behaviours, and the git-checkout path production uses got the weaker one, which
# stopped half-way while the deploy printed "Deployed".
#
# Contract with the caller:
#   * the caller defines `compose` — its own `docker compose` invocation with the
#     right -f set — and `log` / `warn`;
#   * nothing here calls `exit`, and nothing here depends on `set -e`: every step
#     returns a code, or sets variables, that the caller reads with `$?` after a
#     plain call (never as an `if`/`||` condition — see the MUST rule on multi-step
#     deploy steps).

# The modes a stack runs in, each one compose overlay layered over docker-compose.yml, in the
# order of its table. This file names none: the table is the stack's own file `stack-modes`,
# one mode per line — `<mode> <compose file> <what the mode is, for a person>` — the file's
# path relative to the directory `stack-modes` lives in ('#' starts a comment). A stack
# without one has no optional part. Both roads read it here: the bundle's installer names its
# modes in install.conf, scripts/deploy-stack.sh in infrastructure/deploy.conf.
STACK_MODES=()
STACK_MODE_FILES=()
STACK_MODE_MEANINGS=()
# Why the last `stack_load_modes` refused, for the caller to print.
STACK_MODES_FAILURE=""
# The `docker compose` command, with the stack's -f files, a remedy tells an operator to run.
# The caller sets it once its files are known; the files depend on the stack's modes.
STACK_COMPOSE_HINT="docker compose"
# The `-f` arguments of the stack's own compose files, filled by `stack_listed_files`, and why
# its last call refused.
STACK_FILES=()
STACK_FILES_FAILURE=""

# stack_listed_files <stack dir> — fills STACK_FILES with `-f <dir>/docker-compose.yml`, then
# `-f <dir>/<file>` for each file <dir>/stack-compose-files lists: one per line, relative to
# <dir>, '#' starts a comment. A release branch writes that list, and so does
# scripts/quickstart.sh; a source tree has none. A listed file the checkout lacks returns 1
# with STACK_FILES_FAILURE.
stack_listed_files() {
    local dir="$1" listed
    local list="$dir/stack-compose-files"
    STACK_FILES=(-f "$dir/docker-compose.yml")
    STACK_FILES_FAILURE=""
    [[ -f "$list" ]] || return 0
    while IFS= read -r listed || [[ -n "$listed" ]]; do
        listed="${listed%%#*}"
        listed="${listed//[[:space:]]/}"
        [[ -n "$listed" ]] || continue
        if [[ ! -f "$dir/$listed" ]]; then
            STACK_FILES_FAILURE="$list names $listed, which this checkout does not have"
            return 1
        fi
        STACK_FILES+=(-f "$dir/$listed")
    done < "$list"
    return 0
}

# Run by python3 INSIDE the api-gateway container, with its own /health/ready address as argv[1]
# and, after it, the services this stack does not run (stack_switched_off).
# Prints what is not ready, one name per line, and exits 1; exits 0 with nothing printed only when
# the gateway answered, named its peers, and every one of them accepted a connection — except a
# peer whose host is a service this stack does not run: it cannot listen here, so it is not waited
# for. A peer that is no service of the stack's files is waited for like any other.
# The verdict in the body cannot answer this: /health/ready is HTTP 200 always, and right after a
# start every circuit breaker is CLOSED because nothing has called it yet ("ok" with nothing
# listening). Only a connection says a peer listens. An answer naming no peer is not ready either:
# "nobody refuses" is not read off an empty list.
STACK_READY_PROBE='
import json, socket, sys, urllib.request
try:
    body = json.load(urllib.request.urlopen(sys.argv[1], timeout=5))
except Exception as error:
    print(f"api-gateway ({type(error).__name__})")
    sys.exit(1)
switched_off = set(sys.argv[2:])
services = body.get("services") if isinstance(body, dict) else None
peers = {name: s["host"] for name, s in (services or {}).items() if isinstance(s, dict) and s.get("host")}
peers = {name: address for name, address in peers.items() if address.rpartition(":")[0] not in switched_off}
if not peers:
    print("api-gateway (names no service behind it that this stack runs)")
    sys.exit(1)
refusing = []
for name, address in sorted(peers.items()):
    host, _, port = address.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=2).close()
    except (OSError, ValueError):
        refusing.append(name)
print("\n".join(refusing))
sys.exit(1 if refusing else 0)
'

# stack_not_ready <compose args…> — asked inside the stack's own api-gateway container (the
# peers are container names, and a host port may belong to another stack): prints what is not
# accepting connections yet and returns 1, or prints nothing and returns 0 when the gateway and
# every service it pools are. The services come from the gateway's pool, not from a list here;
# the ones this stack does not run are left out (stack_switched_off).
stack_not_ready() {
    local switched_off=() service
    while IFS= read -r service; do
        [[ -n "$service" ]] && switched_off+=("$service")
    done < <(stack_switched_off "$@")
    docker compose "$@" exec -T api-gateway python3 -c "$STACK_READY_PROBE" \
        "http://127.0.0.1:8000/health/ready" "${switched_off[@]+"${switched_off[@]}"}" 2>/dev/null
}

# stack_switched_off <compose args…> — the services the stack's files define and this stack does
# not run (their profile is not active), one per line. When compose cannot say, nothing is
# printed: then every service counts as run, and readiness waits for all of them.
stack_switched_off() {
    local defined running
    defined=$(docker compose "$@" --profile '*' config --services 2>/dev/null) || return 0
    running=$(docker compose "$@" config --services 2>/dev/null) || return 0
    comm -23 <(sort <<<"$defined") <(sort <<<"$running")
}

# stack_load_modes <stack-modes file> — fills STACK_MODES, STACK_MODE_FILES (each the path
# from the table's directory) and STACK_MODE_MEANINGS. A missing table is no modes and
# returns 0; a line without a file, or a mode named twice, returns 1 with STACK_MODES_FAILURE.
stack_load_modes() {
    local table="$1" line mode file meaning known
    STACK_MODES=()
    STACK_MODE_FILES=()
    STACK_MODE_MEANINGS=()
    STACK_MODES_FAILURE=""
    [[ -f "$table" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        read -r mode file meaning <<<"$line" || true
        [[ -n "$mode" ]] || continue
        if [[ -z "$file" ]]; then
            STACK_MODES_FAILURE="$table: the mode '$mode' names no compose file"
            return 1
        fi
        for known in "${STACK_MODES[@]+"${STACK_MODES[@]}"}"; do
            if [[ "$known" == "$mode" ]]; then
                STACK_MODES_FAILURE="$table names the mode '$mode' twice"
                return 1
            fi
        done
        STACK_MODES+=("$mode")
        STACK_MODE_FILES+=("$file")
        STACK_MODE_MEANINGS+=("${meaning:-(no description)}")
    done < "$table"
    return 0
}

# _stack_mode_index <mode> — the mode's row in the table; returns 1 for a mode there is none of.
_stack_mode_index() {
    local i
    for i in "${!STACK_MODES[@]}"; do
        [[ "${STACK_MODES[$i]}" == "$1" ]] && { echo "$i"; return 0; }
    done
    return 1
}

# stack_mode_overlay <mode> — the overlay file a mode adds, from the table's directory;
# returns 1 for a mode there is none of.
stack_mode_overlay() {
    local i
    i="$(_stack_mode_index "$1")" || return 1
    echo "${STACK_MODE_FILES[$i]}"
}

# stack_mode_meaning <mode> — what the mode is, in the words of its table.
stack_mode_meaning() {
    local i
    i="$(_stack_mode_index "$1")" || return 1
    echo "${STACK_MODE_MEANINGS[$i]}"
}

# The one-shots the last `stack_run_after_up_one_shots` ran, one entry each, in compose's order:
# the service, who it connects (for a person), its exit code and its
# `<WORD> verdict=… reason="…" remedy="…"` line.
STACK_ONE_SHOTS=()
STACK_ONE_SHOT_SUBJECTS=()
STACK_ONE_SHOT_RCS=()
STACK_ONE_SHOT_LINES=()

# How long a one-shot may run before the deploy stops waiting, when its service names no
# `ai.council.after-up.wait-seconds`. A one-shot with a readiness budget of its own declares a
# longer wait beside it, so that its own verdict — which names the cause — arrives first.
STACK_ONE_SHOT_WAIT_S=900

# When the deploy script sourced this file, in epoch seconds. A one-shot container that
# STARTED after this moment belongs to this deploy: the general `up` may have started it
# itself (compose v2 does, measured 2026-09-17), and its verdict is the one to report.
STACK_STEPS_LOADED_AT="$(date -u +%s)"

# stack_reconcile_env <env_reconcile.py> <env-manifest.json> <env file> <project dir> -f FILE [-f FILE...]
#
# Writes every variable the release's compose files need and .env lacks, never a
# value that would lock out an existing volume. Returns the tool's code: 0 fine,
# 2 something needs a person (already printed), 1 the tool crashed.
stack_reconcile_env() {
    local tool="$1" manifest="$2" env_file="$3" project_dir="$4"
    shift 4
    python3 "$tool" apply --env-file "$env_file" --manifest "$manifest" \
        --project-directory "$project_dir" "$@"
}

# stack_carry_prometheus_history
#
# Moves Prometheus's metric history, once, from the anonymous volume the image declared
# into the named volume the compose file now mounts (`prometheus-data`). Run before the
# general `up`, which recreates the container on the named volume.
#
# WHAT THIS DOES NOT DO
# * It never removes the anonymous volume it copied from: until the copy is proven that
#   volume is the only copy, and a deploy script must not destroy a store (the MUST rule
#   on stateful images). It stays on disk and is named in the log.
# * It does not retry. Once the named volume exists — carried, or created empty by an
#   earlier `up` — the step does nothing; a copy that failed or did not verify is
#   reported, the deploy goes on, and the old volume is still there to copy by hand.
# * It does not stop for long: Prometheus is stopped for the copy, and the `up` that
#   follows starts it on the named volume.
#
# Why: every time the container was removed rather than recreated, Prometheus started
# empty and the old store stayed behind with no owner — 24 such stores, 11.3 GiB, on
# production between April and September 2026.
#
# Returns 0 when there was nothing to carry or the copy verified, 1 when it did not.
stack_carry_prometheus_history() {
    local target
    target="$(compose config --format json 2>/dev/null | python3 -c '
import json, sys
volume = (json.load(sys.stdin).get("volumes") or {}).get("prometheus-data") or {}
print(volume.get("name", ""))
' 2>/dev/null)" || target=""
    [[ -n "$target" ]] || return 0                                  # no named volume in this compose set
    if docker volume inspect "$target" >/dev/null 2>&1; then
        return 0                                                    # carried already, or made by an earlier up
    fi
    local container
    container="$(compose ps -a -q prometheus 2>/dev/null | tail -1)" || container=""
    [[ -n "$container" ]] || return 0                               # a fresh install: nothing ran before
    local kind="" source=""
    read -r kind source <<<"$(docker inspect --format \
        '{{range .Mounts}}{{if eq .Destination "/prometheus"}}{{.Type}} {{.Name}}{{end}}{{end}}' \
        "$container" 2>/dev/null)" || true
    [[ "$kind" == "volume" && -n "$source" ]] || return 0           # the store is not an anonymous volume

    local project image
    project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$container" 2>/dev/null)" || project=""
    image="$(docker inspect --format '{{.Config.Image}}' "$container" 2>/dev/null)" || image=""
    if [[ -z "$project" || -z "$image" ]]; then
        warn "Prometheus history: could not read the running container — not carried; the old store is volume $source"
        return 1
    fi

    log "Carrying Prometheus history from volume $source into $target"
    if ! compose stop prometheus >/dev/null 2>&1; then
        warn "Prometheus history: could not stop prometheus to copy its store — not carried; the old store is volume $source"
        return 1
    fi
    # Labelled as compose's own, so the `up` that follows mounts it instead of refusing a
    # volume "not created by Docker Compose".
    if ! docker volume create --label "com.docker.compose.project=$project" \
            --label "com.docker.compose.volume=prometheus-data" "$target" >/dev/null 2>&1; then
        warn "Prometheus history: could not create volume $target — not carried; the old store is volume $source"
        return 1
    fi
    # The old container's own image runs the copy: it is on this host already, and it has
    # the shell tools. As root, keeping every file's owner, and the volume root handed to
    # whoever owned the old one (Prometheus runs as nobody).
    if ! docker run --rm --network none --user 0 --entrypoint sh \
            -v "$source:/from:ro" -v "$target:/to" "$image" \
            -c 'cp -a /from/. /to/ && chown "$(stat -c %u:%g /from)" /to' >/dev/null 2>&1; then
        warn "Prometheus history: the copy into $target failed — the history is still in volume $source"
        return 1
    fi
    local counts from_files from_kib to_files to_kib
    counts="$(docker run --rm --network none --user 0 --entrypoint sh \
        -v "$source:/from:ro" -v "$target:/to:ro" "$image" \
        -c 'echo "$(find /from | wc -l) $(du -sk /from | cut -f1) $(find /to | wc -l) $(du -sk /to | cut -f1)"' \
        2>/dev/null)" || counts=""
    read -r from_files from_kib to_files to_kib <<<"$counts" || true
    if [[ -z "$from_files" || "$from_files" != "$to_files" || "$from_kib" != "$to_kib" ]]; then
        warn "Prometheus history: the copy does not match its source (files ${from_files:-?} -> ${to_files:-?}, KiB ${from_kib:-?} -> ${to_kib:-?}) — the history is still in volume $source"
        return 1
    fi
    log "Prometheus history carried: ${to_files} files, ${to_kib} KiB; the old volume $source is left in place"
    return 0
}

# ---------------------------------------------------------------------------
# Bringing the stack up
# ---------------------------------------------------------------------------
# `compose up -d` gives up on a `service_healthy` dependency the moment Docker calls it unhealthy,
# a fixed window (neo4j: 30 s + 5 checks of 10 s), and leaves what stands behind it Created. Docker
# goes on checking, so a service that was only slow turns healthy a moment later. Measured
# 2026-11-03 on a loaded 8 GB host: Neo4j said `Started.` after 124 s, compose had quit at about 80 s,
# the deploy stopped under `set -e`, and running it again went through.
#
# So what is still running with a healthcheck that has not passed is waited for, bounded, and `up`
# runs again: it is idempotent and starts what it left Created. Anything else (an exited container,
# a port in use, a refused gate) is a real failure, and waiting would only hide it for ten minutes.
STACK_SETTLE_SECONDS=600
STACK_UP_FAILURE=""

# Running containers whose healthcheck has not passed yet, one "<name> <health>" per line. Empty
# means nothing is worth waiting for; a state that cannot be read returns 1 rather than say so.
stack_containers_still_settling() {
    local rows
    rows="$(compose ps --format '{{.Name}} {{.State}} {{.Health}}' 2>/dev/null)" || return 1
    awk '$2 == "running" && ($3 == "starting" || $3 == "unhealthy") { print $1, $3 }' <<<"$rows"
}

# The one road the whole stack is started by, on both deploy paths. Returns 1 with the reason in
# STACK_UP_FAILURE, for the caller to name in its own next step.
stack_bring_up() {
    local waited=0 settling
    STACK_UP_FAILURE=""
    while ! compose up -d "$@"; do
        if ! settling="$(stack_containers_still_settling)"; then
            STACK_UP_FAILURE="docker compose up failed and the state of the containers could not be read (what compose printed above says why)"
            return 1
        fi
        if [[ -z "$settling" ]]; then
            STACK_UP_FAILURE="docker compose up failed and no container is still starting, so waiting will not help (what compose printed above says why)"
            return 1
        fi
        log "Not a failure yet: compose stopped waiting for ${settling//$'\n'/, }, and Docker is still checking. Waiting, up to ${STACK_SETTLE_SECONDS}s in all"
        while [[ -n "$settling" ]]; do
            if (( waited >= STACK_SETTLE_SECONDS )); then
                STACK_UP_FAILURE="still not healthy after ${waited}s of waiting: ${settling//$'\n'/, }"
                return 1
            fi
            sleep 5
            waited=$((waited + 5))
            settling="$(stack_containers_still_settling)" || settling=""
        done
    done
    return 0
}

# stack_container_state <service> -> "<state> <exit code>" of its newest container.
#
# Compose has printed `ps --format json` both as NDJSON and as one JSON array
# depending on version (prod runs v5, dev stands v2), so both are accepted. Any parse
# failure degrades to "unknown", which callers treat as not-finished-well, never as fine.
stack_container_state() {
    compose ps -a --format json "$1" 2>/dev/null | python3 -c '
import json, sys

raw = sys.stdin.read().strip()
rows = []
if raw:
    try:
        loaded = json.loads(raw)
        rows = loaded if isinstance(loaded, list) else [loaded]
    except ValueError:
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
if not rows:
    print("absent unknown")
else:
    print(rows[-1].get("State", "unknown"), rows[-1].get("ExitCode", "unknown"))
' 2>/dev/null || echo "unknown unknown"
}

# stack_container_started_at <service> -> epoch seconds its newest container last started,
# or nothing when it has no container or never started. Read through `docker inspect`, whose
# StartedAt is RFC 3339 in UTC; `compose ps` only prints a localised creation time.
stack_container_started_at() {
    local id
    id="$(compose ps -a -q "$1" 2>/dev/null | tail -1)"
    [[ -n "$id" ]] || return 0
    docker inspect --format '{{.State.StartedAt}}' "$id" 2>/dev/null | python3 -c '
import sys
from datetime import datetime, timezone

raw = sys.stdin.read().strip()
if raw and not raw.startswith("0001-"):
    stamp = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    print(int(stamp.timestamp()))
' 2>/dev/null || true
}

# _stack_wait_for_one_shot <service> <seconds> -> "<state> <exit code>" once it is no longer
# running, or "timeout <code>" after <seconds>. It never stops anything.
_stack_wait_for_one_shot() {
    local waited=0 state="unknown" code="unknown"
    while :; do
        read -r state code <<<"$(stack_container_state "$1")" || true
        case "$state" in
            running|created|restarting) ;;
            *) break ;;
        esac
        if (( waited >= $2 )); then
            state="timeout"
            break
        fi
        sleep 5
        waited=$((waited + 5))
    done
    echo "$state $code"
}

# stack_find_after_up_one_shots — one line per service of the composed files that carries the
# label `ai.council.after-up`: "<service>\t<who it connects>\t<seconds to wait>". The label is
# the service's own declaration that it is a one-shot connecting AI Council to something after
# `up`; this file names none. Returns 1 when the compose set cannot be read.
stack_find_after_up_one_shots() {
    local config
    config="$(compose config --format json 2>/dev/null)" || return 1
    printf '%s' "$config" | python3 -c '
import json, sys

default = sys.argv[1]
for name, spec in ((json.load(sys.stdin) or {}).get("services") or {}).items():
    labels = (spec or {}).get("labels") or {}
    subject = labels.get("ai.council.after-up") if isinstance(labels, dict) else None
    if subject:
        wait = str(labels.get("ai.council.after-up.wait-seconds") or default)
        print(f"{name}\t{subject}\t{wait if wait.isdigit() else default}")
' "$STACK_ONE_SHOT_WAIT_S"
}

# _stack_run_one_shot <service> <seconds> -> "<exit code>\t<verdict line>"
#
# Gets the one-shot's verdict for THIS deploy, running it at most once:
#
# * a run still in flight is waited for — never recreated. Recreating it stopped it in the
#   middle of its work (measured 2026-09-17: compose v2's general `up` had already started it;
#   the explicit recreate stopped that instance, which kept working for its stop grace and wrote
#   its result after its replacement existed);
# * a run that started during this deploy is READ: its exit code and last verdict line;
# * otherwise — no container, or one from an earlier deploy (compose v5 does not rerun an
#   exited one-shot on `up`) — it is started explicitly with `--force-recreate` and waited for.
#
# Waiting polls the container state, which reads the same on compose v2 and v5;
# `--abort-on-container-exit` semantics do not have to be trusted.
_stack_run_one_shot() {
    local svc="$1" wait_s="$2" state code started line rc
    read -r state code <<<"$(_stack_wait_for_one_shot "$svc" "$wait_s")" || true
    started="$(stack_container_started_at "$svc")"
    if [[ "$state" != "timeout" ]] && ! { [[ "$state" == "exited" && -n "$started" ]] \
            && (( started >= STACK_STEPS_LOADED_AT )); }; then
        if ! compose up -d --no-deps --force-recreate "$svc" >/dev/null 2>&1; then
            printf '1\tONE_SHOT verdict=CANNOT reason="the %s container could not be started" remedy="%s up --no-deps --force-recreate %s"\n' \
                "$svc" "$STACK_COMPOSE_HINT" "$svc"
            return 0
        fi
        read -r state code <<<"$(_stack_wait_for_one_shot "$svc" "$wait_s")" || true
    fi

    line="$(compose logs --no-log-prefix --tail 200 "$svc" 2>/dev/null \
        | grep -E '^[A-Z][A-Z0-9_]* verdict=' | tail -1 || true)"
    case "$state" in
        exited) rc="$code" ;;
        timeout)
            rc=3
            [[ -n "$line" ]] || line="ONE_SHOT verdict=NOT_READY reason=\"still running after ${wait_s} s\" remedy=\"docker compose logs -f ${svc}\""
            ;;
        *) rc=1 ;;
    esac
    [[ -n "$line" ]] || line="ONE_SHOT verdict=CANNOT reason=\"the one-shot ended as ${state}/${code} without a verdict\" remedy=\"docker compose logs ${svc}\""
    printf '%s\t%s\n' "$rc" "$line"
}

# stack_run_after_up_one_shots — run every one-shot the composed files declare
# (stack_find_after_up_one_shots) and keep each one's verdict in STACK_ONE_SHOTS,
# STACK_ONE_SHOT_SUBJECTS, STACK_ONE_SHOT_RCS and STACK_ONE_SHOT_LINES. Call it after the stack
# is up. Always returns 0; a compose set it cannot read is warned about and runs nothing.
stack_run_after_up_one_shots() {
    STACK_ONE_SHOTS=()
    STACK_ONE_SHOT_SUBJECTS=()
    STACK_ONE_SHOT_RCS=()
    STACK_ONE_SHOT_LINES=()
    local found svc subject wait_s rc line
    if ! found="$(stack_find_after_up_one_shots)"; then
        warn "could not read the compose set to find its one-shots — none was run"
        return 0
    fi
    while IFS=$'\t' read -r svc subject wait_s; do
        [[ -n "$svc" ]] || continue
        log "Connecting AI Council to ${subject} (${svc})"
        IFS=$'\t' read -r rc line <<<"$(_stack_run_one_shot "$svc" "$wait_s")" || true
        STACK_ONE_SHOTS+=("$svc")
        STACK_ONE_SHOT_SUBJECTS+=("$subject")
        STACK_ONE_SHOT_RCS+=("${rc:-1}")
        STACK_ONE_SHOT_LINES+=("$line")
    done <<<"$found"
    return 0
}

# stack_verdict_field <verdict line> <field> — verdict | reason | remedy.
stack_verdict_field() {
    printf '%s' "$1" | python3 -c '
import json, re, sys

line, field = sys.stdin.read(), sys.argv[1]
if field == "verdict":
    m = re.search(r"verdict=(\S+)", line)
    print(m.group(1) if m else "UNKNOWN")
else:
    m = re.search(field + r"=(\"(?:[^\"\\\\]|\\\\.)*\")", line)
    print(json.loads(m.group(1)) if m else "")
' "$2" 2>/dev/null || echo ""
}

# stack_report_after_up_verdicts — print each one-shot's outcome; call it as the LAST thing the
# operator reads. Returns 0 when every one ended with exit 0, 4 otherwise: "the stack is up,
# something it should be connected to is not".
stack_report_after_up_verdicts() {
    local i subject verdict reason remedy status=0
    for i in "${!STACK_ONE_SHOTS[@]}"; do
        subject="${STACK_ONE_SHOT_SUBJECTS[$i]}"
        verdict="$(stack_verdict_field "${STACK_ONE_SHOT_LINES[$i]}" verdict)"
        reason="$(stack_verdict_field "${STACK_ONE_SHOT_LINES[$i]}" reason)"
        remedy="$(stack_verdict_field "${STACK_ONE_SHOT_LINES[$i]}" remedy)"
        if [[ "${STACK_ONE_SHOT_RCS[$i]}" == "0" ]]; then
            log "${subject}: ${verdict} — ${reason}"
            continue
        fi
        status=4
        echo -e "\033[0;31m"
        echo "${subject} is NOT connected. The stack is up, but what needs ${subject} will fail."
        echo "  verdict: ${verdict}"
        echo "  reason:  ${reason}"
        [[ -n "$remedy" ]] && echo "  do:      ${remedy}"
        echo "  details: docker compose logs ${STACK_ONE_SHOTS[$i]}"
        echo -e "\033[0m"
    done
    return "$status"
}
