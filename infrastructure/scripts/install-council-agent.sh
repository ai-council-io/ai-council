#!/usr/bin/env bash
#
# install-council-agent.sh — one-shot bootstrap for the VM-side agent.
#
# Runs on a developer's VM once.  Creates a dedicated system user, installs the
# agent runtime under ``/opt/council-agent/runtimes/``, drops a systemd unit,
# renders ``/etc/council-agent/config.env`` with the JWT the UI minted, and starts
# the daemon. The runtime comes the way Council's manifest says:
#   * ``host-runtime.tar.zst`` — the same archive the Council host's local agent
#     runs: a standalone Python, the venv with council-agent, claude, Node, codex,
#     gemini and the browser tool (RN-D25). Nothing is fetched from the internet:
#     the VM needs a route to Council and nothing else (RN-D10).
#   * no archive (the open build) — the agent's wheels and its pinned requirements
#     from Council, and the runtime recipe, which fetches Python, uv, the vendor
#     CLIs, Node and the browser from the internet; the VM then needs both.
# Every file Council serves is checked against the manifest's sha256.
#
# Invocation (from the UI's copy-paste hint):
#
#     AI_COUNCIL_API_TOKEN=<jwt> \
#     COUNCIL_HOST=council.example.com \
#         bash -c "$(curl -fsSL https://${COUNCIL_HOST}/install-council-agent.sh)"
#
# The UI's install_command already populates ``AI_COUNCIL_API_TOKEN``;
# the operator only needs to choose ``COUNCIL_HOST`` (the public FQDN
# of their Council deployment).  AGENT_GRPC_PORT defaults to 50100 —
# override only if the operator placed agent-gateway behind an edge
# proxy on a non-default port.
#
# COUNCIL_SCHEME defaults to ``https`` for production deployments. For
# a local docker-compose smoke (no TLS) override with
# ``COUNCIL_SCHEME=http`` and the bootstrap curl + runtime fetch will
# both stay on plain HTTP. Production must keep the default — the JWT
# is in the bootstrap URL via env, not in the request body, but the
# runtime download is a remote-code-execution channel.
#
# Exit codes:
#   0   success
#   10  environment / prerequisites missing
#   20  missing required env (AI_COUNCIL_API_TOKEN or COUNCIL_HOST)
#   30  a file of the agent runtime could not be downloaded from Council or
#       failed its sha256 check
#   40  the agent runtime could not be unpacked or built, or failed its smoke test
#   50  systemd enable/start failed
#
# Re-running is safe: the script is idempotent — existing user /
# config / unit are updated in place; a runtime already live is kept, a
# new one is unpacked beside it and swapped in atomically.
#
# Runbook: docs/council-agent-deploy.md

set -euo pipefail

# Leave the operator's directory before anything else. The install runs git as
# the service user, and git refuses to start in a directory it cannot read
# ("fatal: failed to stat '<cwd>'"); the one-liner runs from wherever the
# operator stands, and on Ubuntu 24.04 a home directory is 0750. Nothing here
# reads a relative path, so / is as good a place as any and readable by all.
cd /

# ---- Tunables (overridable via env) ----------------------------------------

INSTALL_PREFIX="${INSTALL_PREFIX:-/opt/council-agent}"
CONFIG_DIR="${CONFIG_DIR:-/etc/council-agent}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
SERVICE_USER="${SERVICE_USER:-council-agent}"
SERVICE_GROUP="${SERVICE_GROUP:-council-agent}"

# Default agent-gateway port is the ADR-025 public port (50100).
AGENT_GRPC_PORT="${AGENT_GRPC_PORT:-50100}"

# URL scheme for fetching from Council. ``https`` in production; ``http`` is
# a local-dev escape hatch (docker-compose without TLS termination).
COUNCIL_SCHEME="${COUNCIL_SCHEME:-https}"
COUNCIL_BASE_URL="${COUNCIL_SCHEME}://${COUNCIL_HOST:-unset}"

# The manifest names the runtime and its sha256 (T-VMU). The Phase 1.4
# pre-flight asks for it before anything else happens, so a wrong
# COUNCIL_HOST — or a Council built without the agent runtime — surfaces in
# seconds instead of after the long install.
COUNCIL_MANIFEST_URL="${COUNCIL_BASE_URL}/agent/manifest.json"

# ---- Where tasks run ---------------------------------------------------------
# host (DEFAULT): every task runs as a child process of the agent on this VM, as
# on the Council host's local agent (RN-D15, RN-D26) — everything it needs is in
# the runtime from Council.
# sysbox (opt-in, Model B): every task runs in its own unprivileged sysbox
# container. Provisioning it pins docker 26.1.x + containerd 1.7.x from
# download.docker.com, sysbox-ce from github.com and builds the workspace image
# from Docker Hub — it NEEDS THE INTERNET, which the default never does.
#
# The default is for a VM with no history. A re-install keeps what the VM already
# runs: the default moved from sysbox to host (RN-D26), and picking it up on a
# re-run would move an existing VM's tasks out of their containers unasked. Naming
# a mode on the command line still wins, and is the way off Model B.
kept_config_value() {
    local file="${CONFIG_DIR}/config.env"
    [[ -r "${file}" ]] || return 0
    sed -n "s/^$1=//p" "${file}" | tail -n 1
}
WORKSPACE_CONTAINER_MODE="${WORKSPACE_CONTAINER_MODE:-$(kept_config_value AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE)}"
WORKSPACE_CONTAINER_MODE="${WORKSPACE_CONTAINER_MODE:-host}"
WORKSPACE_IMAGE="${WORKSPACE_IMAGE:-$(kept_config_value AI_COUNCIL_AGENT_WORKSPACE_IMAGE)}"
WORKSPACE_IMAGE="${WORKSPACE_IMAGE:-ai-council-workspace:latest}"
SYSBOX_VERSION="${SYSBOX_VERSION:-0.7.0}"
STAND_CACHE_CONTAINER="council-registry-cache"

# ---- Helpers ---------------------------------------------------------------

log()  { printf '%s %s\n' "[install-council-agent]" "$*" >&2; }
fail() { log "ERROR: $1"; exit "${2:-1}"; }

# Retry COMMAND up to TRIES times with linear backoff. Network steps (downloads,
# apt, image build) are the flaky ones on NAT'd VMs; a single transient blip must
# not abort provisioning. Returns the command's status after the final attempt.
retry() {
    local tries="$1" desc="$2"; shift 2
    local i=1
    while true; do
        if "$@"; then
            return 0
        fi
        if [ "${i}" -ge "${tries}" ]; then
            log "  ${desc}: still failing after ${tries} attempts"
            return 1
        fi
        log "  ${desc}: attempt ${i}/${tries} failed — retrying in $((i * 5))s"
        sleep $((i * 5))
        i=$((i + 1))
    done
}

# Match dockerd's bridge MTU to the primary interface MTU. Phase 1.5 pins the
# GUEST interface (e.g. ens3) to the path MTU (commonly 1370 behind a NAT bridge),
# but Docker's default bridge stays at 1500 — so every container/build transfer
# larger than the path MTU blackholes: apt/npm/chromium downloads stall until the
# build timeout, the exact silent hang that left sysbox image-less. Setting
# daemon.json "mtu" makes the bridge inherit the correct value. Idempotent;
# restarts dockerd only when the value actually changes.
# ---------------------------------------------------------------------------
# Pull-through image cache for the task stands.
#
# Every stand is a sysbox container with its OWN dockerd whose storage lives in
# the container's writable layer — measured 24 GB on a live stand — so `docker rm`
# at task teardown discards every image it ever pulled. Without a cache each task
# re-downloads postgres, neo4j, qdrant, temporal, python, node, caddy… over the
# host's uplink before it can run anything.
#
# A registry in proxy mode fetches each layer ONCE per VM and serves it over the
# docker bridge afterwards. Protocol-level on purpose: it covers whatever images a
# project happens to need, now and later, with no list to keep in sync (see the
# "Correctness must not depend on a hand-maintained registry" convention).
#
# NOT a shared /var/lib/docker bind mount: two dockerds writing one image store
# corrupt its metadata, and stands run concurrently. This shares the BYTES without
# sharing mutable daemon state.
#
# Bound to the bridge gateway only — never the VM's public interface. An open
# pull-through cache is an open proxy for Docker Hub.
# ---------------------------------------------------------------------------
# Root-side reclaim of what the unprivileged agent cannot remove.
# See council-agent-reap.sh for the why, council-agent-reap-lib.sh for the how —
# the install routine is shared with the toolkit updater so that a fix to it
# reaches VMs that will never run this script again.
install_reaper() {
    local base="${COUNCIL_SCHEME}://${COUNCIL_HOST}/agent"
    if ! retry 3 "download reaper installer" curl -fsSL --max-time 60 \
        -o /tmp/council-agent-reap-lib.sh "${base}/council-agent-reap-lib.sh"; then
        log "  WARNING: could not fetch the reaper installer — stand storage will accumulate"
        return 0
    fi
    # shellcheck source=/dev/null
    . /tmp/council-agent-reap-lib.sh
    while IFS= read -r line; do log "  ${line}"; done < <(reap_install_units "${base}" 2>&1)
}

run_stand_registry_cache() {
    local name="${STAND_CACHE_CONTAINER}" port="${COUNCIL_REGISTRY_PORT:-5000}" bip
    # The address stands reach us on: the docker bridge gateway.
    bip="$(docker network inspect bridge \
        --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}' 2>/dev/null)"
    if [ -z "${bip}" ]; then
        log "  WARNING: no docker bridge gateway — skipping the stand image cache"
        return 0
    fi

    if [ "$(docker inspect -f '{{.State.Running}}' "${name}" 2>/dev/null)" = "true" ]; then
        log "  stand image cache already running on ${bip}:${port}"
        return 0
    fi
    docker rm -f "${name}" >/dev/null 2>&1 || true

    # A named volume, so the cache survives the container being recreated by a
    # later install run — that persistence is the entire point.
    docker volume create "${name}-data" >/dev/null 2>&1 || true
    if docker run -d --name "${name}" --restart unless-stopped \
        -p "${bip}:${port}:5000" \
        -v "${name}-data:/var/lib/registry" \
        -e REGISTRY_PROXY_REMOTEURL=https://registry-1.docker.io \
        -e REGISTRY_STORAGE_DELETE_ENABLED=true \
        registry:2 >/dev/null 2>&1; then
        log "  stand image cache listening on ${bip}:${port} (proxy → registry-1.docker.io)"
    else
        # Never fatal: a stand probes the mirror and falls back to pulling upstream.
        log "  WARNING: could not start the stand image cache — stands will pull upstream"
    fi
}

match_docker_bridge_mtu() {
    local iface mtu cur dj="/etc/docker/daemon.json" tmp
    iface="$(ip -4 -o route show default 2>/dev/null | awk '{print $5; exit}')"
    [ -z "${iface}" ] && { log "  WARNING: no default route — cannot align docker MTU"; return 0; }
    mtu="$(cat "/sys/class/net/${iface}/mtu" 2>/dev/null || true)"
    [ -z "${mtu}" ] && { log "  WARNING: cannot read ${iface} MTU — leaving docker default"; return 0; }
    cur="$(docker network inspect bridge 2>/dev/null \
        | grep -oE '"com.docker.network.driver.mtu": *"[0-9]+"' | grep -oE '[0-9]+' | head -1)"
    if [ "${cur}" = "${mtu}" ]; then
        log "  docker bridge MTU already ${mtu} (matches ${iface})"
        return 0
    fi
    mkdir -p /etc/docker
    if [ -f "${dj}" ]; then
        command -v jq >/dev/null 2>&1 || fail "jq required to safely edit ${dj}" 12
        tmp="$(mktemp)"
        if jq --argjson m "${mtu}" '. + {mtu: $m}' "${dj}" > "${tmp}" 2>/dev/null; then
            mv "${tmp}" "${dj}"
        else
            rm -f "${tmp}"
            fail "could not merge mtu=${mtu} into ${dj}" 12
        fi
    else
        printf '{ "mtu": %s }\n' "${mtu}" > "${dj}"
    fi
    systemctl restart docker >/dev/null 2>&1 || fail "docker restart failed after setting MTU ${mtu}" 12
    sleep 2
    log "  docker bridge MTU set to ${mtu} (matched ${iface}); dockerd restarted"
}

usage() {
    cat >&2 <<'USAGE'
install-council-agent.sh — bootstrap the AI Council VM agent (run once, as root).

Invocation (from the UI's copy-paste hint):
    AI_COUNCIL_API_TOKEN=<jwt> COUNCIL_HOST=<host> \
        bash -c "$(curl -fsSL https://<host>/install-council-agent.sh)"

Parameters (environment variables):
  AI_COUNCIL_API_TOKEN   (required) VM-agent JWT minted by the UI (Settings → Developer VMs).
  COUNCIL_HOST           (required) Host the VM reaches Council at (FQDN or IP).
  COUNCIL_SCHEME         https (default) | http  — http only for local docker-compose.
  AGENT_GRPC_PORT        agent-gateway port (default 50100).

  WORKSPACE_CONTAINER_MODE  host (DEFAULT) | sysbox
        host   = every task runs as a child process of the agent on this VM. The
                 agent, claude, codex, gemini and the browser tool all come in the
                 runtime: from Council alone when it serves the runtime archive,
                 otherwise built here from the internet (see below).
        sysbox = Model B: every task runs in its own unprivileged sysbox container
                 (the install pins docker 26.1.x + containerd 1.7.x, installs
                 sysbox-ce, and builds the workspace image). NEEDS THE INTERNET:
                 download.docker.com, github.com and Docker Hub.
  WORKSPACE_IMAGE        per-task image tag (default ai-council-workspace:latest).
  SYSBOX_VERSION         sysbox-ce version to install (default 0.7.0).

Needs on the VM: curl, systemd, tar, python3 (reads the manifest), and either
  * zstd, when Council serves the runtime archive — nothing else is fetched; or
  * xz and the internet, when it does not (the open build): the runtime is built
    here from github.com, nodejs.org, claude.ai, the npm registry, PyPI, the
    Playwright CDN and the distribution's apt mirrors.

Re-running is safe (idempotent): config/unit are updated in place, and a runtime
already live is kept. The mode this VM runs in is kept, and so is any setting you
added to config.env; only what this script writes itself is replaced. Neither the
vendor sign-ins nor ~/.claude/settings.json are touched. Re-run with
WORKSPACE_CONTAINER_MODE=sysbox to convert a host VM to Model B, or with
WORKSPACE_CONTAINER_MODE=host to take one off it.
USAGE
}

case "${1:-}" in
    -h | --help) usage; exit 0 ;;
esac

# Model B (opt-in via WORKSPACE_CONTAINER_MODE=sysbox): provision the host
# substrate so the worker can run INSIDE a per-task sysbox container with its own
# inner docker. Unlike everything else here it downloads from the internet —
# docker from download.docker.com, sysbox from github.com, the workspace image's
# bases from Docker Hub — so it runs only when asked for. When sysbox is the
# requested mode, provisioning either SUCCEEDS or FAILS LOUD — a hard exit naming the missing piece + the build
# log path. A half-provisioned runtime that silently degrades to host is exactly
# the failure this must surface (runtime host-fallback in the agent is a SEPARATE
# safety net; the installer, asked for sysbox, delivers it or fails). Network steps
# retry; the image build streams to a log. Idempotent. Default "host" → a no-op.
# Called after the config render, before the daemon starts.
#
# Verified recipe (council-vm-2404, Ubuntu 24.04 / kernel 6.8): docker MUST be
# pinned <=26.1.x + containerd 1.7.x (Docker 29 / containerd 2.x break sysbox —
# OCI "time" namespace, nestybox/sysbox#1011); Ubuntu's
# apparmor_restrict_unprivileged_userns=1 is left ON (sysbox coexists, no sysctl
# workaround needed).
provision_workspace_runtime() {
    # Only when asked for: the default host mode needs nothing from the internet.
    [ "${WORKSPACE_CONTAINER_MODE:-host}" = "sysbox" ] || return 0
    local image="${WORKSPACE_IMAGE:-ai-council-workspace:latest}"
    local sysbox_ver="${SYSBOX_VERSION:-0.7.0}"
    local arch codename dver cver ws_ctx
    arch="$(dpkg --print-architecture)"
    codename="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
    log "Model B: provisioning sysbox workspace-container runtime (codename=${codename}) — downloads from the internet"

    # 1) Pinned system Docker (sysbox needs containerd 1.7.x, not 2.x).
    if [ ! -f /etc/apt/keyrings/docker.asc ]; then
        install -m 0755 -d /etc/apt/keyrings
        curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc || true
        chmod a+r /etc/apt/keyrings/docker.asc 2>/dev/null || true
    fi
    echo "deb [arch=${arch} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${codename} stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -qq 2>/dev/null || true
    # NB: no early ``exit`` in awk — it would close the pipe while ``apt-cache``
    # is still writing, and under ``set -o pipefail`` the resulting SIGPIPE (141)
    # from apt-cache aborts the whole install (a flaky, output-size-dependent
    # race). Let awk consume all input; ``sort -V | tail`` then picks the newest
    # matching patch (any 26.1.x / 1.7.x works for sysbox).
    dver="$(apt-cache madison docker-ce 2>/dev/null | awk -F'|' '/5:26\.1\./{gsub(/ /,"",$2);print $2}' | sort -V | tail -n1)"
    cver="$(apt-cache madison containerd.io 2>/dev/null | awk -F'|' '/1\.7\./{gsub(/ /,"",$2);print $2}' | sort -V | tail -n1)"
    if [ -n "${dver}" ] && [ -n "${cver}" ]; then
        if DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-downgrades \
            "docker-ce=${dver}" "docker-ce-cli=${dver}" "containerd.io=${cver}" \
            docker-buildx-plugin docker-compose-plugin >/dev/null 2>&1; then
            apt-mark hold docker-ce docker-ce-cli containerd.io >/dev/null 2>&1 || true
            log "  docker pinned + held: docker-ce=${dver} containerd.io=${cver}"
        else
            log "  WARNING: pinned docker install failed — sysbox likely won't work"
        fi
    else
        log "  WARNING: no docker-ce 26.1.x / containerd 1.7.x for ${codename} — skipping pin"
    fi
    systemctl enable --now docker >/dev/null 2>&1 || true
    command -v docker >/dev/null 2>&1 \
        || fail "docker is not installed and could not be: Model B downloads it from download.docker.com. On a VM with no internet, run this again with WORKSPACE_CONTAINER_MODE=host, and tasks run as processes on the VM." 12

    # 1a) docker group for the agent user, as early as there IS one: the group comes
    #     with docker-ce. Early so a later step that hangs (apt lock, slow image build)
    #     still leaves the agent docker run/exec/rm access. The council-agent daemon
    #     is (re)started after this function returns, so a fresh process picks up the
    #     new supplementary group; no manual restart needed.
    usermod -aG docker "${SERVICE_USER}" || fail "could not add ${SERVICE_USER} to the docker group" 12
    log "  ${SERVICE_USER} added to docker group"

    # 1b) Align the docker bridge MTU to the (PMTUD-pinned) interface MTU. MUST run
    #     UNCONDITIONALLY — not only when building the image — because the worker's
    #     own traffic INSIDE each sysbox container (git clone, pip/npm) rides the
    #     same bridge, so a 1500-vs-1370 mismatch blackholes runtime downloads too,
    #     not just the one-time image build.
    match_docker_bridge_mtu

    # 2) sysbox-ce (registers sysbox-runc + restarts dockerd). Idempotent. BEFORE any
    #    container: its post-install refuses while Docker holds one ("cannot proceed
    #    due to existing Docker containers"), so the stand cache below has to wait. A
    #    cache left by an attempt that failed here is this script's own and comes back
    #    in 2c; any other container is the operator's, and the refusal is logged for them.
    mkdir -p /var/log/council-agent
    if ! docker info 2>/dev/null | grep -q sysbox-runc; then
        if retry 3 "download sysbox-ce ${sysbox_ver}" curl -fSL --retry 5 \
            --retry-connrefused --max-time 300 -o /tmp/sysbox-ce.deb \
            "https://github.com/nestybox/sysbox/releases/download/v${sysbox_ver}/sysbox-ce_${sysbox_ver}.linux_${arch}.deb"; then
            docker rm -f "${STAND_CACHE_CONTAINER}" >/dev/null 2>&1 || true
            local sysbox_log="/var/log/council-agent/sysbox-install.log"
            if DEBIAN_FRONTEND=noninteractive apt-get install -y /tmp/sysbox-ce.deb > "${sysbox_log}" 2>&1; then
                log "  sysbox-ce ${sysbox_ver} installed (sysbox-runc registered)"
            else
                log "  WARNING: sysbox-ce install failed — last lines of ${sysbox_log}:"
                tail -n 12 "${sysbox_log}" 2>/dev/null | while IFS= read -r _l; do log "    ${_l}"; done
            fi
        else
            log "  WARNING: could not download sysbox-ce ${sysbox_ver}"
        fi
    fi

    # 2b) Ensure the sysbox daemons are actually RUNNING. The .deb registers the
    #     sysbox-runc runtime but does not reliably leave sysbox-fs / sysbox-mgr up
    #     (observed: sysbox-fs 'failed/inactive' right after install). Without the
    #     /run/sysbox/*.sock daemons, every sysbox container create fails with
    #     "failed to get sysbox-fs mountpoint". ``enable --now`` is idempotent.
    if command -v sysbox-runc >/dev/null 2>&1; then
        systemctl enable --now sysbox >/dev/null 2>&1 || true
    fi

    # 2c) Pull-through image cache for the stands. After 1b so it rides the
    #     corrected bridge MTU, after 2 because it is a container, and before the
    #     workspace image build so that build benefits from it too.
    run_stand_registry_cache

    # 2d) Root-side reclaim of what the unprivileged agent cannot remove: sysbox
    #     storage orphaned by removed stands (/var/lib/sysbox is root-only — 4.1 GB
    #     measured 2026-07-31 in a directory whose container no longer existed, on
    #     a disk that then filled and killed a live task), and stands Council
    #     condemned whose removal failed on root-owned files.
    install_reaper

    # 3) Build the workspace image from the staged build context (served at /agent/
    #    by stage-agent-files.sh). Align the bridge MTU FIRST so the heavy
    #    apt/npm/chromium downloads don't blackhole; stream the FULL build output to
    #    a log (no silent >/dev/null) so a failure is diagnosable; retry the fetch
    #    and the build (NAT'd VMs blip + layer cache makes a retry cheap). Skipped
    #    idempotently when the image already exists.
    local build_log="/var/log/council-agent/workspace-build.log"
    # Rebuild when the CONTEXT changed, not merely when the image is absent.
    #
    # Keying on existence alone means a Dockerfile fix never reaches a VM that
    # already has the image: the tag is ``:latest`` forever and the check passes.
    # Measured 2026-07-29 — the base image ships docker compose 2.6.0, which
    # cannot parse a nested ``${VAR:-${HOME}/x}`` interpolation, so no worker on
    # an existing VM could bring a modern project up; the fix was in the
    # Dockerfile and could not land. Same failure family as a toolkit that never
    # updates, and it gets the same answer: derive identity from content.
    local ctx_digest="" ws_marker="/var/lib/council-agent/workspace-image.digest"
    if curl -fsSL --retry 3 --max-time 120 -o /tmp/ws-build-probe.tar.gz \
        "${COUNCIL_SCHEME}://${COUNCIL_HOST}/agent/ai-council-workspace-build.tar.gz" 2>/dev/null; then
        ctx_digest="$(sha256sum /tmp/ws-build-probe.tar.gz | awk '{print $1}')"
        rm -f /tmp/ws-build-probe.tar.gz
    fi
    local have_digest=""
    [ -r "${ws_marker}" ] && have_digest="$(cat "${ws_marker}" 2>/dev/null)"

    if docker image inspect "${image}" >/dev/null 2>&1 \
       && { [ -z "${ctx_digest}" ] || [ "${ctx_digest}" = "${have_digest}" ]; }; then
        # Present AND current — or we could not reach Council to ask, in which
        # case keep what works rather than rebuilding blind.
        log "  workspace image already present and current: ${image}"
    else
        if [ -n "${have_digest}" ] && [ "${ctx_digest}" != "${have_digest}" ]; then
            log "  workspace build context changed — rebuilding ${image}"
        fi
        ws_ctx="$(mktemp -d)"
        if ! retry 3 "fetch workspace build context" curl -fSL --retry 5 \
            --retry-connrefused --max-time 300 -o /tmp/ws-build.tar.gz \
            "${COUNCIL_SCHEME}://${COUNCIL_HOST}/agent/ai-council-workspace-build.tar.gz"; then
            rm -rf "${ws_ctx}"
            fail "could not fetch ai-council-workspace-build.tar.gz from ${COUNCIL_HOST}/agent/ (run stage-agent-files.sh on the Council host)" 12
        fi
        tar xzf /tmp/ws-build.tar.gz -C "${ws_ctx}"
        log "  building ${image} — full progress streamed to ${build_log} (multi-minute) ..."
        local build_attempt=1 build_max=2 build_ok=0
        while [ "${build_attempt}" -le "${build_max}" ]; do
            if docker build --progress=plain -t "${image}" \
                -f "${ws_ctx}/infrastructure/docker/workspace/Dockerfile" "${ws_ctx}" \
                >> "${build_log}" 2>&1; then
                build_ok=1
                break
            fi
            log "  build attempt ${build_attempt}/${build_max} failed (see ${build_log})"
            build_attempt=$((build_attempt + 1))
        done
        rm -rf "${ws_ctx}"
        if [ "${build_ok}" != 1 ]; then
            log "  ---- last 25 lines of ${build_log} ----"
            tail -n 25 "${build_log}" 2>/dev/null | while IFS= read -r _l; do log "    ${_l}"; done
            fail "workspace image build failed after ${build_max} attempts — full log: ${build_log}" 12
        fi
        [ -n "${ctx_digest}" ] && printf '%s\n' "${ctx_digest}" > "${ws_marker}"
        log "  workspace image built: ${image}"
    fi

    # 4) Hard readiness gate — PROVE sysbox actually launches the workspace image.
    #    "image present + sysbox-runc registered" is necessary but NOT sufficient:
    #    the sysbox-fs/sysbox-mgr daemons must be live and the image must boot. The
    #    image runs systemd as PID1, so test it the way the agent uses it — a
    #    DETACHED run + exec — NEVER a foreground `run ... <cmd>` (that boots init
    #    and never exits → would hang the install). sysbox requested (mode != host),
    #    so a non-functional runtime is a hard FAILURE, not a buried warning.
    if docker image inspect "${image}" >/dev/null 2>&1 \
        && docker info 2>/dev/null | grep -q sysbox-runc; then
        local probe_cid probe_state
        probe_cid="$(timeout 60 docker run -d --runtime=sysbox-runc "${image}" 2>/dev/null || true)"
        sleep 4
        probe_state="$(docker inspect -f '{{.State.Running}}' "${probe_cid}" 2>/dev/null || echo false)"
        if [ "${probe_state}" = "true" ] && docker exec "${probe_cid}" true >/dev/null 2>&1; then
            docker rm -f "${probe_cid}" >/dev/null 2>&1 || true
        else
            docker rm -f "${probe_cid}" >/dev/null 2>&1 || true
            fail "sysbox runtime registered + image present, but a test container failed to run/exec — sysbox daemons down? check 'systemctl status sysbox sysbox-fs sysbox-mgr'." 12
        fi
        # The agent decides for itself at startup, by asking this as its own user
        # (workspace_container.sysbox_runtime_available), and falls back to host on a
        # "no". Root being able to run a stand says nothing about that answer.
        local agent_runtimes
        agent_runtimes="$(sudo -u "${SERVICE_USER}" docker info --format '{{json .Runtimes}}' 2>/dev/null || true)"
        if [[ "${agent_runtimes}" != *sysbox-runc* ]] \
            || ! sudo -u "${SERVICE_USER}" docker image inspect "${image}" >/dev/null 2>&1; then
            fail "sysbox works for root but not for ${SERVICE_USER}, so the agent would fall back to host: check that it is in the docker group." 12
        fi
        log "  sysbox workspace runtime READY (image=${image}; detached run+exec verified; visible to ${SERVICE_USER})"
    else
        local have_img have_rt
        have_img="$(docker image inspect "${image}" >/dev/null 2>&1 && echo yes || echo NO)"
        have_rt="$(docker info 2>/dev/null | grep -q sysbox-runc && echo yes || echo NO)"
        fail "sysbox workspace runtime NOT ready (image=${have_img}, sysbox-runc=${have_rt}). Re-run the installer, or pass WORKSPACE_CONTAINER_MODE=host to skip sysbox." 12
    fi
}

# The agent fetches its hooks just after it starts; a task needs them, so say here if it did not. Not
# fatal: the agent keeps trying, and the reason is in its log. Compared with what Council serves, so
# a package left by an earlier install does not read as this one working.
report_agent_hooks() {
    local hooks_root served held=""
    hooks_root="$(getent passwd "${SERVICE_USER}" | cut -d: -f6)/.claude/hooks"
    served="$(curl -fsS --max-time 15 "${COUNCIL_BASE_URL}/agent/ai-council-hooks.tar.gz.sha256" 2>/dev/null || true)"
    if [[ -n "${served}" ]]; then
        for _ in $(seq 1 30); do
            held="$(cat "${hooks_root}/.ai-council-hooks-package" 2>/dev/null || true)"
            [[ "${held}" == "${served}" ]] && break
            sleep 2
        done
    fi
    if [[ -n "${served}" && "${held}" == "${served}" && -d "${hooks_root}/ai-council-conventions" ]]; then
        log "  convention hooks in place under ${hooks_root} (${served:0:12})"
        report_agent_hook_program "${hooks_root}"
        return 0
    fi
    log ""
    log "  WARNING: the agent has not taken the convention hooks from ${COUNCIL_BASE_URL}/agent/."
    log "  Tasks run without the project's rules until it does. It keeps trying; the reason is in:"
    log "    journalctl -u council-agent | grep 'hook package'"
    log ""
}

# The hook program (council-hooks, HK-2) the agent keeps beside the hooks, this machine's build only.
# No hook runs on it yet, so a program that is not there is a warning naming where the agent says why.
report_agent_hook_program() {
    local program="$1/ai-council-bin/council-hooks" answer
    if answer="$("${program}" version 2>&1)"; then
        log "  hook program in place: ${answer}"
        return 0
    fi
    log "  WARNING: the hook program at ${program} does not answer 'version': ${answer:-no output}"
    log "  The hooks work without it today; hooks that move to it in later releases will not run here:"
    log "    journalctl -u council-agent | grep 'hook program'"
}

require_root() {
    if [[ "${EUID}" -ne 0 ]]; then
        fail "must run as root (use sudo or a root shell)" 10
    fi
}

require_cmd() {
    command -v "$1" >/dev/null 2>&1 || fail "missing required command: $1" 10
}

# ---- Phase 1: environment checks -------------------------------------------

require_root
require_cmd curl
require_cmd systemctl
require_cmd useradd
require_cmd install

# python3 (any version) reads the manifest's JSON — the runtime's own interpreter
# is not on disk yet when the manifest is parsed. zstd is asked for once the
# manifest says the runtime comes as an archive.
require_cmd tar
require_cmd sha256sum
require_cmd python3

if [[ -z "${AI_COUNCIL_API_TOKEN:-}" ]]; then
    fail "AI_COUNCIL_API_TOKEN env var is required (mint via UI Settings → Developer VMs)" 20
fi
if [[ -z "${COUNCIL_HOST:-}" ]]; then
    fail "COUNCIL_HOST env var is required (e.g. council.example.com)" 20
fi

log "prerequisites OK (root, tar, python3)"

# ---- Phase 1.4: pre-flight — Council serves the agent ----------------------
#
# Operators often invoke this script with::
#
#     curl -fsSL ${SCHEME}://${SOURCE_HOST}/install-council-agent.sh | bash
#
# while leaving ``COUNCIL_HOST=localhost`` from a copy-pasted docker-
# compose dev hint, or transposing host/IP between Council and a proxy.
# Ask for the manifest first, so the misconfiguration — or a Council whose ui
# was built without the agent runtime — surfaces in seconds with an actionable
# hint instead of after the MTU probe and the download.
# ``SKIP_MANIFEST_PROBE=1`` opts out for custom mirrors that reject HEAD.
if [[ "${SKIP_MANIFEST_PROBE:-0}" == "1" ]]; then
    log "skipping the manifest reachability probe (SKIP_MANIFEST_PROBE=1)"
else
    if ! curl -fsSI -o /dev/null --max-time 10 "${COUNCIL_MANIFEST_URL}" 2>/dev/null; then
        log "ERROR: cannot reach ${COUNCIL_MANIFEST_URL}"
        log ""
        log "  COUNCIL_HOST is currently '${COUNCIL_HOST}' (scheme '${COUNCIL_SCHEME}')."
        log "  Either this is not the Council host that gave you this install script,"
        log "  or that Council does not serve the agent (its ui image carries no"
        log "  /agent/manifest.json)."
        log ""
        log "  If you ran"
        log ""
        log "      curl -fsSL <SCHEME>://<HOST>/install-council-agent.sh | bash"
        log ""
        log "  then COUNCIL_HOST must be that same <HOST>, not 'localhost'"
        log "  (unless Council is actually running on this VM)."
        log ""
        log "  Re-run with the correct host, e.g."
        log ""
        log "      AI_COUNCIL_API_TOKEN=... COUNCIL_HOST=<that_host> \\"
        log "          bash -c \"\$(curl -fsSL <SCHEME>://<that_host>/install-council-agent.sh)\""
        log ""
        log "  Override SKIP_MANIFEST_PROBE=1 only if your mirror rejects HEAD"
        log "  but serves GET correctly."
        exit 30
    fi
    log "Council serves the agent (manifest reachable)"
fi

# ---- Phase 1.5: PMTUD black-hole detect + auto-fix ------------------------
#
# Many cheap NAT bridges (multipass on Linux is the canonical case;
# KVM/libvirt with default network config is another) hand the guest
# a DHCP-derived MTU of 1500 while the bridge itself only carries
# 1376–1450. Any outbound TLS handshake fragments past that path MTU
# get dropped at the host with ICMP "Frag needed", but the guest's
# DF=1 SYN/handshake retransmits forever — symptom is
# ``gnutls_handshake() failed`` inside ``git clone`` or ``curl``
# hanging at the TLS phase, even though ICMP and small TCP work fine.
#
# We probe by sending a 1450-byte payload to ${COUNCIL_HOST} with the
# Don't-Fragment bit set. If the kernel reports a smaller path MTU,
# we pin the primary interface to that value via netplan so the fix
# survives reboots. ``SKIP_MTU_FIX=1`` opts out for environments that
# manage networking centrally (corp VM templates, custom CNI, etc.).
if [[ "${SKIP_MTU_FIX:-0}" == "1" ]]; then
    log "skipping MTU detection (SKIP_MTU_FIX=1)"
elif ! command -v ping >/dev/null 2>&1 || ! command -v ip >/dev/null 2>&1; then
    log "skipping MTU detection (ping or ip not available)"
else
    primary_iface="$(ip -4 -o route show default 2>/dev/null | awk '{print $5; exit}')"
    if [[ -z "${primary_iface}" ]]; then
        log "skipping MTU detection (no default route)"
    else
        link_mtu="$(ip -o link show "${primary_iface}" 2>/dev/null | grep -oE 'mtu [0-9]+' | awk '{print $2}')"
        # Probe payload 1450 + 28 byte IP/ICMP overhead ≈ 1478. If the
        # path MTU is less than that, kernel reports it via ICMP frag-
        # needed and ping prints the suggested value.
        #
        # Probe target must be *outside* the NAT — ICMP to the gateway
        # itself never traverses the NAT and never trips PMTUD, so a
        # local COUNCIL_HOST (e.g. 10.x.x.1 in docker-compose dev) would
        # falsely report "MTU OK". Try a couple of well-known public
        # IPs first; fall back to COUNCIL_HOST only if none responded.
        suggested_mtu=""
        for probe_host in 1.1.1.1 8.8.8.8 "${COUNCIL_HOST}"; do
            probe_output="$(ping -M do -s 1450 -c 1 -W 2 "${probe_host}" 2>&1 || true)"
            if echo "${probe_output}" | grep -q 'mtu = [0-9]\+'; then
                suggested_mtu="$(echo "${probe_output}" | grep -oE 'mtu = [0-9]+' | awk '{print $3}' | head -1)"
                break
            fi
            # If the probe returned a successful reply (no frag-needed),
            # PMTUD is fine for this path — stop trying further hosts.
            if echo "${probe_output}" | grep -q 'bytes from'; then
                break
            fi
        done
        # The probe above targets a PUBLIC host (1.1.1.1 / 8.8.8.8) so
        # it sees the Internet path MTU — but the reverse-RPC stream to
        # agent-gateway rides INSIDE Council's docker-compose network,
        # whose driver MTU is usually lower (e.g. 1370 by default in
        # ai-council's compose) than the public path the probe walked.
        # If the guest matches the probed MTU exactly, a few-byte
        # mismatch silently truncates frames on the docker bridge
        # without ICMP frag-needed — the symptom is "stream session
        # ended with error; will reconnect" every 60s for hours, then
        # the next handshake happens to fit and traffic flows again
        # (observed 2026-05-26 as Finding #3).  Subtract a safety
        # margin so the guest MTU sits ≤ the smallest docker bridge
        # MTU operators commonly configure.  Tunable via
        # ``MTU_SAFETY_MARGIN``; default 8 covers compose defaults of
        # 1370–1380 against a 1376 detected guest MTU.
        mtu_safety_margin="${MTU_SAFETY_MARGIN:-8}"
        if [[ -n "${suggested_mtu}" && "${suggested_mtu}" -gt "${mtu_safety_margin}" ]]; then
            suggested_mtu=$((suggested_mtu - mtu_safety_margin))
        fi
        if [[ -z "${suggested_mtu}" ]]; then
            log "MTU OK (${primary_iface} = ${link_mtu}, no PMTUD complaint observed)"
        elif [[ "${suggested_mtu}" -ge "${link_mtu}" ]]; then
            log "MTU OK (${primary_iface} = ${link_mtu}, path MTU = ${suggested_mtu})"
        else
            log "PMTUD black hole detected: link=${link_mtu}, path=${suggested_mtu} (after safety margin ${mtu_safety_margin}) — pinning ${primary_iface} to ${suggested_mtu}"
            ip link set "${primary_iface}" mtu "${suggested_mtu}" \
                || fail "failed to apply MTU ${suggested_mtu} to ${primary_iface}" 10
            mtu_netplan="/etc/netplan/99-council-agent-mtu.yaml"
            mkdir -p /etc/netplan
            # CRITICAL: use the SAME ethernet ID as cloud-init's default
            # netplan (e.g. ``ens3``) so netplan MERGES the two configs
            # for the same physical NIC instead of treating them as two
            # competing logical interfaces.  An earlier revision used
            # a separate ``council-agent-default`` ID with a ``match:``
            # block; netplan accepted it but at boot the kernel saw two
            # logical configs racing for the same NIC, networkd refused
            # to bring it up, and the VM hung in cloud-init forever
            # (reproducible via ``multipass list`` showing "Starting"
            # indefinitely).  Sharing the ID with cloud-init is the
            # idiomatic way to layer a single setting (MTU) on top of
            # an existing config without having to re-declare DHCP, etc.
            cat > "${mtu_netplan}" <<EOF
# Generated by install-council-agent.sh — pins guest MTU to match
# the upstream NAT bridge so outbound TLS / git clone don't hit a
# PMTUD black hole. Re-run the install script to refresh.
#
# Uses the same ethernet ID (${primary_iface}) as cloud-init's
# 50-cloud-init.yaml so the two configs merge instead of conflict.
network:
  version: 2
  ethernets:
    ${primary_iface}:
      mtu: ${suggested_mtu}
EOF
            chmod 0600 "${mtu_netplan}"
            if command -v netplan >/dev/null 2>&1; then
                # ``netplan apply`` reloads systemd-networkd via dbus and
                # can wedge for tens of seconds — sometimes indefinitely
                # — when the very interface we're reconfiguring is the
                # one the active SSH session traverses (``ens3`` on
                # multipass guests is the canonical case). The MTU is
                # already live via ``ip link set`` above; the netplan
                # write is for *reboot persistence* only.  Cap the
                # reload at 20s and degrade to "non-persistent across
                # reboot, re-run the script if you reboot" rather than
                # let the entire install hang.
                if command -v timeout >/dev/null 2>&1; then
                    if ! timeout 20 netplan apply >/dev/null 2>&1; then
                        log "netplan apply timed out / failed — runtime MTU is set, persistence deferred (re-run install after reboot if needed)"
                    fi
                else
                    netplan apply >/dev/null 2>&1 \
                        || log "netplan apply emitted warnings (likely Open vSwitch unrelated) — continuing"
                fi
            else
                log "netplan not present — runtime MTU set but reboot will revert"
            fi
        fi
    fi
fi

# ---- Phase 1.6: what tasks run with ----------------------------------------
#
# claude, codex, gemini, Node, the Playwright MCP server with its chromium, and
# jq for the convention hooks all come in the runtime Phase 4 stages (RN-D25) —
# unpacked from Council's archive, or built from the network by the same recipe
# the archive is built with. The unit puts /opt/ai-council/bin first on PATH, and the
# agent writes its own browser entry into mcp.json from the unit's
# AI_COUNCIL_AGENT_BROWSER_* settings (reconcile_shipped_browser).

# ---- Phase 2: system user + directories ------------------------------------

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
    log "creating system user ${SERVICE_USER}"
    useradd \
        --system \
        --home-dir "/home/${SERVICE_USER}" \
        --create-home \
        --shell /usr/sbin/nologin \
        "${SERVICE_USER}"
else
    log "system user ${SERVICE_USER} already exists — reusing"
fi

install -d -m 0755 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" "${INSTALL_PREFIX}"
# Task work tree lives under /var/lib so it survives the systemd unit's
# ``ProtectHome=yes`` sandbox.  Tightened to 0750 — repo contents may
# be sensitive and there is no need for world readability.
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" "/var/lib/council-agent"
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" "/var/lib/council-agent/dev"
# T-VMU — agent-writable update + health dirs (sandbox ReadWritePaths
# covers /var/lib/council-agent).  The agent drops request.json + the
# liveness marker here; the root updater drops result.json + previous.
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" "/var/lib/council-agent/update"
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" "/var/lib/council-agent/health"
install -d -m 0750 -o root -g "${SERVICE_GROUP}" "${CONFIG_DIR}"

# AI Council MCP config for the workspace claude sessions (worker + mentor).
# Without this the bridge runs ``--strict-mcp-config`` with no server list →
# ZERO MCP tools, so the agents cannot reach project conventions/knowledge and
# fall back to shelling out (slow, can't read graph-stored rules). The
# orchestrator points ``--mcp-config`` at this exact path
# (``settings.workspace_mcp_config_path``). The mcp-server forwards the caller's
# Authorization header to api-gateway (per-user auth — no shared server token),
# so we embed the VM-agent JWT here; the gateway then scopes every MCP call to
# the VM's owner/company. The value is inlined by the shell at install time
# (this heredoc is unquoted) — Claude's ``--mcp-config`` does NOT expand
# ``${VAR}`` and the VM env uses a different name anyway.
#
# The endpoint is the Council ORIGIN, not mcp-server's own :8090. Two reasons,
# both learned the hard way:
#
#   * The origin is the ONE address this VM is known to reach — everything above
#     was downloaded from ${COUNCIL_SCHEME}://${COUNCIL_HOST}/agent/, so if it
#     were unreachable there would be no agent here to configure. ui nginx
#     proxies /mcp to mcp-server, so it serves the same endpoint. :8090 is a
#     second, unverified assumption: a release keeps it published only for
#     backward compat with laptop clients.
#   * :8090 is plain HTTP (mcp-server publishes 8090:8080). COUNCIL_SCHEME
#     defaults to https and the UI's own install one-liner passes https, so the
#     old default produced https://<host>:8090/mcp — a TLS handshake against a
#     plaintext port, which can never connect.
#
# Override with COUNCIL_MCP_URL for a non-default deployment.
COUNCIL_MCP_URL="${COUNCIL_MCP_URL:-${COUNCIL_SCHEME}://${COUNCIL_HOST}/mcp}"
# The worker's second MCP server, Playwright (headless browser e2e), is NOT
# written here: the agent writes it on every start from the unit's
# AI_COUNCIL_AGENT_BROWSER_* settings, pointing at the launcher and chromium the
# runtime ships (reconcile_shipped_browser) — the same entry the Council host's
# local agent gets, kept current when a new runtime moves the files. It also
# moves an entry an older install wrote (``playwright-mcp`` from npm) onto them.
# Its screenshots and traces land in this directory, OUTSIDE the worktree: without
# it the server writes them relative to its cwd, which is the task's repo —
# observed 2026-07-29, two PNGs of a verification run sat in `git status` next to
# the worker's real changes.
PLAYWRIGHT_OUTPUT_DIR="${PLAYWRIGHT_OUTPUT_DIR:-/var/lib/council-agent/browser-output}"
mkdir -p "${PLAYWRIGHT_OUTPUT_DIR}"
chown council-agent:council-agent "${PLAYWRIGHT_OUTPUT_DIR}" 2>/dev/null || true
log "writing AI Council MCP config (${COUNCIL_MCP_URL}) → /var/lib/council-agent/mcp.json"
cat > /var/lib/council-agent/mcp.json <<MCPJSON
{
  "mcpServers": {
    "ai-council": {
      "type": "http",
      "url": "${COUNCIL_MCP_URL}",
      "headers": {
        "Authorization": "Bearer ${AI_COUNCIL_API_TOKEN}"
      }
    }
  }
}
MCPJSON
# 0640 (not world-readable): the file now embeds the VM-agent JWT.
chown "${SERVICE_USER}:${SERVICE_GROUP}" /var/lib/council-agent/mcp.json
chmod 0640 /var/lib/council-agent/mcp.json

# Pre-create vendor CLI home dirs so the systemd unit's
# ``ReadWritePaths`` (see Phase 6) finds them at load time even when
# the operator hasn't yet run the interactive vendor login. Each CLI
# (claude / codex / gemini) keeps its runtime state and OAuth refresh
# tokens under ${SERVICE_USER}'s ${HOME}/.{claude,codex,gemini}/. If
# those dirs are missing when systemd tries to apply the
# ReadWritePaths whitelist, the unit fails to start.
service_home="$(getent passwd "${SERVICE_USER}" | cut -d: -f6)"
if [[ -n "${service_home}" ]]; then
    for vendor_dir in .claude .codex .gemini; do
        install -d -m 0700 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" \
            "${service_home}/${vendor_dir}"
    done

    # One-time vendor-login detect-and-guide. The vendor CLI authenticates via
    # the operator's OAuth, stored at ``${service_home}/.claude/.credentials.json``
    # and bind-mounted (rw) into EVERY task container — login is ONCE PER VM, not
    # per task, and the in-container worker refreshes the same inode. Interactive
    # OAuth can't run in this headless bootstrap, so DETECT a missing login and
    # print a loud, actionable hint rather than letting the operator discover it
    # only when the first task's worker fails with "Not logged in". (service_home
    # is known here — Phase 2 created the user — so no getent-on-missing-user that
    # would trip ``set -o pipefail`` on a clean VM.)
    if grep -qs -e '"ANTHROPIC_AUTH_TOKEN"[[:space:]]*:' -e '"ANTHROPIC_API_KEY"[[:space:]]*:' \
        "${service_home}/.claude/settings.json"; then
        log "  claude signs in as ${service_home}/.claude/settings.json says — worker can authenticate"
    elif [[ ! -s "${service_home}/.claude/.credentials.json" ]]; then
        log ""
        log "  ACTION REQUIRED: claude is installed but NOT logged in on this VM."
        log "  Tasks reuse a single per-VM login."
        log "  Log in ONCE:  sudo -u ${SERVICE_USER} -H /opt/ai-council/bin/claude   (then /login)"
        log "  (or, with a model gateway, put ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN into the"
        log "   \"env\" block of ${service_home}/.claude/settings.json, owned by ${SERVICE_USER})"
        log "  Until then, every task's worker will report 'Not logged in'."
        log ""
    else
        log "  claude credentials present for ${SERVICE_USER} — worker can authenticate"
    fi

    # The convention hooks are not installed here: the agent takes them from Council when it starts
    # and keeps them equal to what Council serves (council_agent.hooks_package), so an update from
    # the UI brings them too, which a step in this script never could. Phase 7 says if it did not.

    # Forge CLI config dirs (gh).  Same pattern as the vendor CLI
    # home dirs above: pre-create + open for write so the systemd unit's
    # ``ReadWritePaths`` (Phase 6) finds them at load time, and so the
    # operator's one-time ``gh auth login`` can
    # write to them without sandbox surprises.  These hold the long-lived
    # OAuth refresh token that git's credential helper (also configured
    # below) consumes for fetch / pull / and any out-of-workspace git
    # command operator runs as ${SERVICE_USER}.  Push goes through the
    # narrower JIT mint via forge-service (T8.3) and does NOT depend on
    # this file.
    for forge_dir in .config .config/gh; do
        install -d -m 0700 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" \
            "${service_home}/${forge_dir}"
    done

    # Default git identity for the service user. Without this, every
    # ``git commit`` from the workspace «Commit» button fails with
    # ``fatal: unable to auto-detect email address`` (rc=128), which
    # rag-service maps to ``UNAVAILABLE`` and the api-gateway surfaces
    # as 503 to the UI — opaque from the operator's point of view.
    # The placeholder identity is intentionally generic-and-clearly-
    # agent-attributed; operators who want commits attributed to a
    # real human can override the file or pass per-task identity once
    # the ``commit_for_task`` RPC carries it (TODO: thread the
    # task-owner's name+email from state-service through the dispatch
    # so commits attribute to the actual user). Idempotent — only
    # writes when the keys are absent so a hand-customised gitconfig
    # is not overwritten.
    gitconfig_file="${service_home}/.gitconfig"
    if [[ ! -f "${gitconfig_file}" ]]; then
        # New file owned by SERVICE_USER, mode 0644 (gitconfig is
        # world-readable by convention; the secrets-bearing file is
        # ``.git-credentials`` next to it which we do NOT touch).
        install -m 0644 -o "${SERVICE_USER}" -g "${SERVICE_GROUP}" \
            /dev/null "${gitconfig_file}"
    fi
    short_host="$(hostname -s 2>/dev/null || echo localhost)"
    sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
        --get user.name >/dev/null 2>&1 \
        || sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
            user.name "AI Council Agent (${short_host})"
    sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
        --get user.email >/dev/null 2>&1 \
        || sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
            user.email "council-agent@${short_host}.local"

    # ---- Remove any ambient URL rewrite from the service user's gitconfig ---
    #
    # ADR-025: this agent reaches the forge over HTTPS with a JIT-minted token
    # and manages no SSH keys. A ``url.<base>.insteadOf`` / ``pushInsteadOf``
    # entry — the legacy install "option B", removed from this script in
    # 2026-06 but still sitting on every VM installed before that — silently
    # rewrites those HTTPS URLs to ``git@host:…`` and the operation dies under
    # systemd with ``Host key verification failed``: no TTY to accept a host
    # key, and ``known_hosts`` is never seeded.
    #
    # It cost two incidents. 2026-06-22: every forge clone abandoned. The fix
    # then made the CLONE immune per-invocation and deliberately left the
    # rewrite in place. 2026-08-21: push hit the identical error, because
    # immunity had been granted one operation at a time. Every remote git
    # operation is immune now — this removes the mine as well, because the
    # reason for leaving it ("the operator's own manual git") does not apply
    # to a system account whose only purpose is running this agent.
    #
    # Scoped to ${SERVICE_USER}'s own gitconfig. No other user's config, and no
    # other setting in this one — a self-hosted forge's TLS CA, proxy and
    # credential helper are exactly what an ``insteadOf``-free HTTPS path still
    # needs.
    mapfile -t stale_rewrites < <(
        sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
            --name-only --get-regexp '^url\..*\.(insteadof|pushinsteadof)$' \
            2>/dev/null || true
    )
    for rewrite_key in "${stale_rewrites[@]}"; do
        [[ -n "${rewrite_key}" ]] || continue
        rewrite_value="$(sudo -u "${SERVICE_USER}" git config \
            --file "${gitconfig_file}" --get-all "${rewrite_key}" 2>/dev/null \
            | tr '\n' ' ' || true)"
        log "WARNING: removing git URL rewrite ${rewrite_key} = ${rewrite_value}"
        log "  (ADR-025: the agent uses HTTPS only; this rewrite re-routes it"
        log "   to SSH and fails with 'Host key verification failed')"
        sudo -u "${SERVICE_USER}" git config --file "${gitconfig_file}" \
            --unset-all "${rewrite_key}" || true
    done
fi

# Model B (opt-in, needs the internet): provision the sysbox workspace-container
# runtime + image. No-op in the default host mode. It comes before everything the
# live agent runs from (its toolkit, runtime, settings and unit): this is the step
# most likely to fail, and a VM it fails on keeps working as it was.
provision_workspace_runtime

# ---- Phase 3: updater machinery + manifest -----------------------------------

workdir="$(mktemp -d -t council-agent-install.XXXXXX)"
trap 'rm -rf "${workdir}"' EXIT

# T-VMU — fetch + install the remote-update machinery (shared runtime lib,
# root updater + its safety hooks, systemd units), served from the same
# /agent/ location as the runtime.  Installed BEFORE the runtime so the
# first install uses the SAME blue/green routine the updater does — single
# source of truth, no handcrafted duplicate install logic.
log "fetching toolkit-update machinery from ${COUNCIL_BASE_URL}/agent/"
_fetch_artifact() {  # name dest mode
    local name="$1" dest="$2" mode="$3"
    curl -fsSL --max-time 30 -o "${workdir}/${name}" "${COUNCIL_BASE_URL}/agent/${name}" \
        || fail "could not download ${name}" 30
    install -D -m "${mode}" -o root -g root "${workdir}/${name}" "${dest}"
}
_fetch_artifact council-agent-venv-lib.sh \
    /usr/local/lib/council-agent/council-agent-venv-lib.sh 0644
_fetch_artifact council-agent-update.sh /usr/local/sbin/council-agent-update.sh 0750
_fetch_artifact council-agent-rollback-if-unconfirmed.sh \
    /usr/local/sbin/council-agent-rollback-if-unconfirmed.sh 0750
_fetch_artifact council-agent-boot-guard.sh \
    /usr/local/sbin/council-agent-boot-guard.sh 0755
_fetch_artifact council-agent-update.service \
    "${SYSTEMD_DIR}/council-agent-update.service" 0644
_fetch_artifact council-agent-update.path \
    "${SYSTEMD_DIR}/council-agent-update.path" 0644

# Source the shared lib for the blue/green first install below.
export INSTALL_PREFIX SERVICE_USER SERVICE_GROUP
# shellcheck source=/dev/null
. /usr/local/lib/council-agent/council-agent-venv-lib.sh

# The manifest names the bundle (content-derived) and the runtime with its
# sha256. One that names no runtime is refused with the reason: an older
# Council serving wheels, or a ui built without the agent runtime.
log "fetching manifest from ${COUNCIL_MANIFEST_URL}"
manifest="$(curl -fsSL --max-time 30 "${COUNCIL_MANIFEST_URL}")" \
    || fail "could not download manifest.json" 30
parsed="$(printf '%s' "${manifest}" | cav_parse_manifest)" \
    || fail "Council's manifest names no agent runtime this script can install (see above)" 30
INSTALL_BUNDLE_ID="$(printf '%s\n' "${parsed}" | sed -n '1p')"
[[ -n "${INSTALL_BUNDLE_ID}" ]] || fail "manifest has no bundle_id" 30
runtime_rows="$(printf '%s\n' "${parsed}" | sed '1d')"
log "latest toolkit bundle: ${INSTALL_BUNDLE_ID}"
# The archive is a zstd tar. Without it the runtime is built from the network
# pieces, and that build says itself which address it could not reach.
if [[ "${runtime_rows%%$'\t'*}" == runtime ]]; then
    require_cmd zstd
else
    log "this Council serves no runtime archive: the runtime is built here, from the network"
fi

# ---- Phase 4: blue/green runtime install -------------------------------------

# Stage the runtime into runtimes/bundle-<id> beside whatever runs now — fetched
# and verified, unpacked or built, smoke-tested with its own Python — then
# atomically point ``current`` (and /opt/ai-council) at it. A re-install never
# wipes a running runtime; a failed download, unpack or build leaves the live
# agent untouched. A bundle already live and intact is kept as it is.
if [[ "$(cav_current_bundle_id)" == "${INSTALL_BUNDLE_ID}" \
        && -x "$(cav_runtime_path "${INSTALL_BUNDLE_ID}")/venv/bin/council-agent" ]]; then
    log "runtime ${INSTALL_BUNDLE_ID} is already live — keeping it"
else
    mkdir -p "${CAV_RUNTIMES_DIR}"
    stage_rc=0
    cav_stage_runtime "${COUNCIL_BASE_URL}" "${INSTALL_BUNDLE_ID}" "${runtime_rows}" || stage_rc=$?
    case "${stage_rc}" in
        0) : ;;
        1) fail "the agent runtime could not be downloaded from Council or failed its sha256 check" 30 ;;
        2) fail "the agent runtime could not be unpacked or built (see above)" 40 ;;
        *) fail "the agent runtime ${INSTALL_BUNDLE_ID} failed its smoke test" 40 ;;
    esac
    # A re-install keeps the runtime it replaces as the rollback target — but only
    # a runtime: a venv from the layout before RN-D25 has no venv/ inside and
    # could not run under this unit.
    live="$(readlink -f "${CAV_CURRENT}" 2>/dev/null || true)"
    if [[ -n "${live}" && -x "${live}/venv/bin/council-agent" ]]; then
        printf '%s\n' "${live}" > "${CAV_PREVIOUS_FILE}"
    else
        rm -f "${CAV_PREVIOUS_FILE}"
    fi
    cav_make_current "${INSTALL_BUNDLE_ID}" \
        || fail "could not make runtime ${INSTALL_BUNDLE_ID} live (see above)" 40
    cav_chown_prefix
fi

# ---- Phase 5: render config.env --------------------------------------------

# Auto-detect VM's primary outbound IP (T10.4.followup-b.2) — the
# address Caddy reaches the dev-server preview at.  Uses `ip route get`
# to query the kernel for the source IP it would use when reaching a
# public-ish address.  ``1.1.1.1`` is just a routing anchor — no packet
# leaves the box, the kernel just resolves the route.
#
# Failure modes:
#  * `ip` missing → tool absent on minimal containers; leave empty so
#    Council's heartbeat forwarder no-ops and the operator can set
#    vm_host via the Settings UI manually.
#  * Multiple interfaces / no default route → `ip route get` may return
#    nothing; same fallback.
#  * Operator-supplied override → ``AI_COUNCIL_AGENT_VM_HOST`` env var
#    wins over auto-detection (e.g. VM behind a stable reverse proxy
#    where outbound IP differs from what Council should dial).
detected_vm_host="${AI_COUNCIL_AGENT_VM_HOST:-}"
if [[ -z "${detected_vm_host}" ]] && command -v ip >/dev/null 2>&1; then
    # ``ip route get 1.1.1.1`` → "1.1.1.1 via 192.168.1.1 dev eth0
    #                              src 192.168.1.50 uid 1000"
    # The 7th field is the source IP on Linux ``iproute2`` output;
    # tolerant `awk` fallback for unusual route formats.
    detected_vm_host="$(ip route get 1.1.1.1 2>/dev/null \
        | awk '{for(i=1;i<NF;i++) if($i=="src") {print $(i+1); exit}}')"
fi
if [[ -n "${detected_vm_host}" ]]; then
    log "auto-detected vm_host=${detected_vm_host}"
else
    log "vm_host auto-detection produced no value; operator must set via Settings UI"
fi

config_file="${CONFIG_DIR}/config.env"
tmp_config="$(mktemp "${config_file}.XXXXXX")"
# Where tasks run is written explicitly so the resolved mode is visible in
# config.env. In sysbox mode the agent still self-checks the runtime at startup
# and degrades to host if it isn't present.
cat > "${tmp_config}" <<EOF
# Generated by install-council-agent.sh on $(date -Is)
# Re-run the install script to regenerate: it replaces the settings it writes
# and keeps any other setting in this file.

AI_COUNCIL_AGENT_JWT_TOKEN=${AI_COUNCIL_API_TOKEN}
AI_COUNCIL_AGENT_COUNCIL_HOST=${COUNCIL_HOST}:${AGENT_GRPC_PORT}
AI_COUNCIL_AGENT_COUNCIL_ORIGIN=${COUNCIL_BASE_URL}
AI_COUNCIL_AGENT_LOG_LEVEL=${AI_COUNCIL_AGENT_LOG_LEVEL:-INFO}
AI_COUNCIL_AGENT_VM_HOST=${detected_vm_host}
AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE=${WORKSPACE_CONTAINER_MODE}
AI_COUNCIL_AGENT_WORKSPACE_IMAGE=${WORKSPACE_IMAGE}
EOF
# Operators write settings here and a re-install must not cost them. What to keep is read
# off what was just rendered, not off a list of this script's settings, so a setting added
# above can never be carried over stale.
if [[ -f "${config_file}" ]]; then
    while IFS= read -r line || [[ -n "${line}" ]]; do
        [[ "${line}" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] || continue
        grep -q "^${line%%=*}=" "${tmp_config}" || printf '%s\n' "${line}" >> "${tmp_config}"
    done < "${config_file}"
fi
# 0640 — readable by root + service group only, not world.
chown "root:${SERVICE_GROUP}" "${tmp_config}"
chmod 0640 "${tmp_config}"
mv "${tmp_config}" "${config_file}"
log "  workspace container mode: ${WORKSPACE_CONTAINER_MODE} (image ${WORKSPACE_IMAGE})"

log "wrote ${config_file}"

# T-VMU — updater config (TRUSTED, root-written).  The root updater reads
# ONLY this for the host it fetches the manifest + runtime from; it never
# trusts the URL/sha in the agent-dropped request.json.  Kept separate
# from config.env so the agent's EnvironmentFile doesn't carry it.
update_env_file="${CONFIG_DIR}/update.env"
tmp_update_env="$(mktemp "${update_env_file}.XXXXXX")"
cat > "${tmp_update_env}" <<EOF
# Generated by install-council-agent.sh on $(date -Is)
# Trusted source of truth for the privileged toolkit updater (T-VMU).
COUNCIL_BASE_URL=${COUNCIL_BASE_URL}
EOF
chown "root:${SERVICE_GROUP}" "${tmp_update_env}"
chmod 0640 "${tmp_update_env}"
mv "${tmp_update_env}" "${update_env_file}"
log "wrote ${update_env_file}"

# ---- Phase 6: systemd unit --------------------------------------------------

# The unit lives here and only here: this is the text every VM gets
# (tests/unit/test_install_council_agent.py reads it from this heredoc).
unit_file="${SYSTEMD_DIR}/council-agent.service"
cat > "${unit_file}" <<'EOF'
[Unit]
Description=AI Council VM agent (reverse-connect daemon)
Documentation=https://github.com/ai-council-io/ai-council/blob/main/docs/council-agent-deploy.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=council-agent
Group=council-agent
WorkingDirectory=/opt/council-agent
EnvironmentFile=/etc/council-agent/config.env
# T-VMU — crash-loop backstop.  The ``+`` runs it as root (full privs)
# even though the main process drops to council-agent; it reverts
# ``current`` to ``previous`` if a freshly-installed bundle never confirms
# a live Council stream across repeated restarts, so the VM self-heals
# with no SSH even if the updater + its ExecStopPost hook are both dead.
ExecStartPre=+/usr/local/sbin/council-agent-boot-guard.sh
# The runtime from Council, as on the Council host's local agent (RN-D25): its
# claude, codex, gemini and jq (the convention hooks need it) come first on PATH —
# the agent calls the vendor CLIs by name, and their launchers run them on the
# shipped Node.
Environment=PATH=/opt/ai-council/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# The browser tool ships too: the agent writes its own MCP entry for it from these.
Environment=AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND=/opt/ai-council/bin/playwright-mcp
Environment=AI_COUNCIL_AGENT_BROWSER_EXECUTABLE=/opt/ai-council/bin/chromium
# ExecStart resolves through the blue/green symlink chain
# (/opt/ai-council -> /opt/council-agent/current -> runtimes/bundle-<id>); the
# updater swaps ``current`` atomically so a restart picks up the new bundle.
ExecStart=/opt/ai-council/venv/bin/council-agent
Restart=on-failure
# Exit 2 (bad config) and 3 (Council rejected / revoked JWT) are operator
# faults the agent cannot retry its way out of — leave the unit inactive
# so the operator sees the rejection and re-enrols, instead of a 10s
# restart loop.  This also stops the T-VMU boot-guard from mistaking an
# auth/config crash-loop for a bad-bundle one and falsely reverting.
RestartPreventExitStatus=2 3
RestartSec=10s
TimeoutStopSec=30s

NoNewPrivileges=yes
ProtectSystem=strict
# read-only (not =yes) so the rest of /home/ stays untouchable. The
# per-vendor home dirs below are explicitly opened for write because
# the CLIs (Claude Code / Codex / Gemini) maintain runtime state under
# their HOME — bash session-env tracking, todo state, project caches —
# AND rotate OAuth refresh tokens in-place. Blocking writes there
# causes EROFS noise on every Bash tool call (visible in the workspace
# chat) and would break the next OAuth refresh after token expiry.
# Credential safety still rests on file mode 0600 + council-agent
# ownership, not on filesystem-level read-only.
ProtectHome=read-only
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
LockPersonality=yes
#
# The agent's OWN home must be fully writable — a hand-picked subset of
# sub-paths is NOT enough.  Vendor CLIs (Claude Code / Codex / Gemini)
# refresh OAuth tokens IN PLACE and serialise that refresh with a lock
# dir at ``$HOME/.claude.lock`` — a SIBLING of ~/.claude, at the HOME
# ROOT, not inside ~/.claude.  A granular ``ReadWritePaths=~/.claude …``
# list misses that $HOME-root lock, so ``mkdir ~/.claude.lock`` hits
# EROFS and Claude Code SILENTLY SKIPS the token refresh — the root
# cause of the workspace 401-after-idle bug (the access token expires,
# the agent's pre-turn refresh runs `claude`, but the lock can't be
# created so the new token is never written, and the turn 401s).  The
# CLIs also scatter state across ~/.cache, ~/.npm, ~/.config and the
# ~/.<vendor>.json dot-files.  Make the home writable and stop playing
# whack-a-mole.  ``ProtectHome=read-only`` above still keeps EVERY OTHER
# user's home read-only; the credential files keep mode 0600 +
# council-agent ownership as the real guard.
ReadWritePaths=/var/lib/council-agent /home/council-agent

StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "${unit_file}"

log "wrote ${unit_file}"

# ---- Phase 7: enable + start -----------------------------------------------

systemctl daemon-reload || fail "systemctl daemon-reload failed" 50
if ! systemctl enable --now council-agent; then
    fail "systemctl enable --now council-agent failed — see 'journalctl -u council-agent' for details" 50
fi

# On a first install ``enable --now`` starts the service. On a re-install the
# agent is still running, its old unit and runtime in place, so ``enable --now``
# changes nothing and this ``restart`` is what moves it onto the new ones.
systemctl restart council-agent || fail "systemctl restart council-agent failed" 50

# Only now: until this restart the old unit may need the runtime this removes, and
# on a VM installed from wheels it does. Failing on the way leaves it all in place.
cav_prune_runtimes

# T-VMU — arm the remote-update trigger.  The .path unit watches for the
# agent's request.json and launches the privileged updater oneshot.
if ! systemctl enable --now council-agent-update.path; then
    fail "systemctl enable --now council-agent-update.path failed" 50
fi

log "council-agent enabled and started"
log "remote toolkit updates armed (council-agent-update.path)"
log "tail logs:   journalctl -u council-agent -f"
log "check state: systemctl status council-agent"

report_agent_hooks

# ---- Phase 8: vendor CLI auth — next-steps for the operator ----------------
#
# council-agent itself is healthy at this point — connected to Council and on
# the heartbeat loop. But the vendor CLI it spawns per task needs to be
# authenticated once: either by a subscription login under ``${SERVICE_USER}``
# (the CLI stores it under that user's home, where the agent finds it), or by a
# model gateway's settings in that user's ~/.claude/settings.json, the one file
# that also reaches a task's container. We don't automate the OAuth flow —
# it's interactive by design. The CLIs live in the runtime, not on sudo's PATH,
# so the commands name them by path.
cat >&2 <<EOF

──────────────────────────────────────────────────────────────────────
  NEXT STEPS — authenticate the vendor CLI under ${SERVICE_USER}
──────────────────────────────────────────────────────────────────────

The agent runs the CLI as the ``${SERVICE_USER}`` system user, so login has to
happen under that user — otherwise the credential file lands in the wrong home
directory and the agent never finds it.

  • claude (Claude Pro / Max subscription)
      sudo -u ${SERVICE_USER} -H /opt/ai-council/bin/claude
      (then /login; credentials → /home/${SERVICE_USER}/.claude/)

  • codex and gemini ship in the same runtime; log in the same way if your
    tasks use them:  sudo -u ${SERVICE_USER} -H /opt/ai-council/bin/codex  (or gemini)

With a model gateway instead of a subscription, put ANTHROPIC_BASE_URL and
ANTHROPIC_AUTH_TOKEN (or ANTHROPIC_API_KEY) into the "env" block of
/home/${SERVICE_USER}/.claude/settings.json, owned by ${SERVICE_USER}, and run
``sudo systemctl restart council-agent``.
──────────────────────────────────────────────────────────────────────

EOF

# ---- Phase 8.5: forge CLI auth — same operator one-time login pattern -----
#
# Workspace «Push» mints credentials JIT via forge-service for the very
# narrow git-push surface, but the agent (and the operator-shell) needs
# git for fetch / pull / `git diff origin/main` / etc.  Those go through
# git's own credential machinery, which has nothing to read until the
# operator does a one-time `gh auth login` under
# ${SERVICE_USER}.  Same shape as the vendor CLI block above — we don't
# automate the OAuth flow, just print copy-paste-ready commands.
cat >&2 <<EOF

──────────────────────────────────────────────────────────────────────
  NEXT STEPS — give git a credential for ${SERVICE_USER}
──────────────────────────────────────────────────────────────────────

The agent's git operations beyond the workspace «Push» button (fetch,
pull, operator-shell git, dev-assist Bash(git diff origin/...)) need
some credential.  Workspace push itself uses a JIT mint via
forge-service and does NOT depend on this — but everything else does.

Pick ONE of two approaches — both are HTTPS.  A is the shortest.

  ⚠ Do NOT configure ``url."git@<host>:".insteadOf "https://<host>/"``
    (the classic "make git use SSH" trick).  This agent clones forge
    repos over HTTPS with a JIT-minted token by design (ADR-025); a
    global insteadOf rewrite silently re-routes that clone to SSH and it
    dies with «Host key verification failed» under systemd (no TTY to
    accept the host key).  The agent now neutralises such a rewrite
    per-clone, but setting one still breaks your own manual git and is
    never needed here — keep auth on HTTPS.

  ─── A. Personal Access Token in ~/.netrc (zero deps, ~30s) ─────────

  1. On GitHub create a fine-grained personal access token with
     Contents: Read and write on the repositories the agent works on:
     GitHub → Settings → Developer settings → Personal access tokens.

  2. On the VM:
       sudo -u ${SERVICE_USER} bash -c "cat > ~/.netrc <<NETRC
       machine <forge-host>
       login <your-github-username>
       password <PASTE-TOKEN-HERE>
       NETRC
       chmod 600 ~/.netrc"

     Replace <forge-host> with the bare hostname: github.com, or your
     GitHub Enterprise Server host.

  ─── B. GitHub CLI with auto-refreshing OAuth (gh) ──────────────────

  Heaviest but plays nicely with multi-user / org policies.

    sudo -u ${SERVICE_USER} -H gh auth login

    sudo -u ${SERVICE_USER} git config --global \\
      credential.https://<host>.helper '!gh auth git-credential'

  Install if missing (gh is in the default Ubuntu repositories):
    sudo apt-get install -y gh

──────────────────────────────────────────────────────────────────────

Verify with:
  sudo -u ${SERVICE_USER} bash -c \\
    "cd /var/lib/council-agent/dev/task-* 2>/dev/null && git fetch origin"

If that completes without «could not read Username», credentials are
wired and the workspace UI's git operations will work end-to-end.

──────────────────────────────────────────────────────────────────────

EOF
