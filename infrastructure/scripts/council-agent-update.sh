#!/usr/bin/env bash
# council-agent-update.sh — privileged toolkit updater (T-VMU).
#
# Runs as a ROOT systemd oneshot (council-agent-update.service), triggered
# by council-agent-update.path when the unprivileged agent drops
# /var/lib/council-agent/update/request.json.  The agent cannot update its
# own runtime or restart itself (hardened sandbox), so this is the only code
# that does so.  Safety contract — a bad bundle can NEVER leave the VM
# without a working agent (there is no SSH):
#
#   * blue/green: stage the new runtime in a sibling dir — the host-runtime
#     archive Council serves (RN-D25), or, when Council serves none, built from
#     the network pieces it serves (OC-7.3) — the live one keeps running
#     untouched until the new one passes a pre-swap smoke test.
#   * integrity: every file Council serves is sha256-verified against the
#     manifest before it is used (fail-closed). From the archive, nothing comes
#     from the internet (RN-D10).
#   * atomic swap: a single rename(2) of the ``current`` symlink.
#   * health gate: after restart, wait for the NEW agent to write a fresh
#     stream-open liveness marker carrying the new bundle id — proves the
#     new code actually connected to Council, not just that it booted.
#   * auto-rollback: if the health gate fails, swap back to ``previous``
#     and restart; the box self-heals with no operator action.
#
# Trust: request.json is an UNTRUSTED hint (it only signals "update
# requested").  The host + everything actionable comes from the
# root-written /etc/council-agent/update.env + the manifest fetched from
# that host over TLS and verified by sha256.  A compromised agent can at
# most trigger a re-install of the legitimate, hash-verified toolkit.
#
# NOT ``set -e``: we must drive rollback on failures explicitly.

set -uo pipefail

TAG="[council-agent-update]"
log() { printf '%s %s\n' "${TAG}" "$*" >&2; }

INSTALL_PREFIX="${INSTALL_PREFIX:-/opt/council-agent}"
VENV_LIB="${VENV_LIB:-/usr/local/lib/council-agent/council-agent-venv-lib.sh}"
UPDATE_ENV="${UPDATE_ENV:-/etc/council-agent/update.env}"
SERVICE="council-agent"
HEALTH_GATE_SECONDS="${HEALTH_GATE_SECONDS:-90}"

# shellcheck source=/dev/null
. "${VENV_LIB}" || { log "cannot source the runtime lib ${VENV_LIB}"; exit 1; }

# Write the agent-readable result.json — delegates to the shared helper
# in council-agent-venv-lib.sh so the updater + both hooks emit an
# identical schema (single source of truth).
write_result() { cav_write_result "$@"; }

# Remove the trigger file so the .path unit doesn't immediately re-fire.
# Done LAST, on every terminal path, so an updater crash leaves the
# request in place and a fresh run retries.
remove_request() { rm -f "${CAV_REQUEST_FILE}"; }

# End a run that reached its verdict WITHOUT swapping: a refused manifest, a runtime
# that failed its download, sha256, unpack or smoke, or a VM already on the bundle.
# The agent reads result.json once, at start, and echoes it in its AgentHello
# (council_agent/client.py) — that echo is the only road the verdict has to Council,
# and the update workflow waits for it. Without a restart Council waits out its
# 10-minute deadline and can only say it never heard back, about an update that was
# refused and changed nothing. Whoever pressed Update accepted a restart: the update
# restarts the agent when it succeeds too.
finish_without_swap() {
    write_result "$@"
    remove_request
    log "restarting ${SERVICE} so it reports this result to Council"
    systemctl restart "${SERVICE}" || log "could not restart ${SERVICE}; Council sees its deadline instead"
    exit 0
}

# Wait for the agent to confirm a live Council stream on ``want_bundle``.
# Freshness is checked with the marker's nanosecond ``at_unix_nanos``
# (strictly newer than ``since_nanos`` captured before the restart), so a
# STALE marker from a same-id bundle can't satisfy the gate.
# Returns: 0 = healthy; 2 = auth/config reject (agent exited 2/3 AFTER the
# swap — NOT a bundle fault, caller must NOT roll back); 1 = timeout.
wait_healthy() {
    local want_bundle="$1" since_nanos="$2" deadline
    deadline=$(( $(date +%s) + HEALTH_GATE_SECONDS ))
    while [ "$(date +%s)" -lt "${deadline}" ]; do
        if [ "$(cav_marker_bundle)" = "${want_bundle}" ] \
            && { [ "$(cav_marker_nanos)" -gt "${since_nanos}" ] 2>/dev/null; } \
            && systemctl is-active --quiet "${SERVICE}"; then
            return 0
        fi
        if cav_exit_is_auth_reject "${since_nanos}"; then
            return 2
        fi
        sleep 2
    done
    return 1
}

# Roll the ``current`` symlink back to a recorded previous runtime + restart.
rollback_to_previous() {
    local prev; prev="$(cat "${CAV_PREVIOUS_FILE}" 2>/dev/null || true)"
    if [ -z "${prev}" ] || [ ! -d "${prev}" ]; then
        log "rollback: no usable previous runtime (${prev:-none})"
        return 1
    fi
    log "rollback: restoring ${prev}"
    cav_point_current_at "${prev}" || return 1
    local rb_nanos; rb_nanos="$(date +%s%N)"
    systemctl restart "${SERVICE}"
    local prev_bundle; prev_bundle="$(cat "${prev}/venv/BUNDLE_ID" 2>/dev/null || true)"
    # 0 = previous confirmed live; anything else = couldn't confirm.
    wait_healthy "${prev_bundle}" "${rb_nanos}"
}

# ---- 0. single-flight lock -------------------------------------------------

mkdir -p "${CAV_UPDATE_DIR}" "${CAV_HEALTH_DIR}"
exec 9>"${CAV_UPDATE_DIR}/.lock"
if ! flock -n 9; then
    log "another updater run owns the lock; exiting"
    exit 0
fi

# ---- 1. trusted config -----------------------------------------------------

if [ ! -r "${UPDATE_ENV}" ]; then
    log "missing ${UPDATE_ENV}"
    finish_without_swap failed "missing ${UPDATE_ENV}"
fi
# shellcheck source=/dev/null
. "${UPDATE_ENV}"   # sets COUNCIL_BASE_URL (scheme://host)
if [ -z "${COUNCIL_BASE_URL:-}" ]; then
    log "COUNCIL_BASE_URL unset in ${UPDATE_ENV}"
    finish_without_swap failed "COUNCIL_BASE_URL unset"
fi

# ---- 2. fetch manifest (single source of truth) ----------------------------

log "fetching manifest from ${COUNCIL_BASE_URL}/agent/manifest.json"
manifest="$(curl -fsSL --max-time 30 "${COUNCIL_BASE_URL}/agent/manifest.json")"
if [ $? -ne 0 ] || [ -z "${manifest}" ]; then
    log "manifest fetch failed"
    finish_without_swap failed "manifest fetch failed"
fi

# Parse via the shared helper: line 1 = bundle_id; line 2 =
# ``runtime<TAB>filename<TAB>sha256<TAB>url``. A manifest that names no runtime
# (an older Council serving wheels) is refused here, with the reason in the log.
parse_err="${CAV_UPDATE_DIR}/.manifest.err"
parsed="$(printf '%s' "${manifest}" | cav_parse_manifest 2>"${parse_err}")"
if [ $? -ne 0 ] || [ -z "${parsed}" ]; then
    reason="$(tail -n 1 "${parse_err}" 2>/dev/null)"
    log "manifest refused: ${reason:-unreadable}"
    rm -f "${parse_err}"
    finish_without_swap failed "manifest refused: ${reason:-unreadable}"
fi
rm -f "${parse_err}"

new_bundle="$(printf '%s\n' "${parsed}" | sed -n '1p')"
current_bundle="$(cav_current_bundle_id)"
log "current=${current_bundle:-none} latest=${new_bundle}"

# ---- idempotent no-op ------------------------------------------------------

if [ -n "${current_bundle}" ] && [ "${current_bundle}" = "${new_bundle}" ]; then
    log "already at ${new_bundle}; nothing to do"
    finish_without_swap noop "" "${new_bundle}"
fi

# ---- 3+4. download + verify, then unpack or build, then smoke ---------------
#
# The lib stages the runtime beside the live one — the archive Council serves, or,
# without one, built from the network pieces — and leaves nothing behind when it
# fails; the live agent is untouched until the swap below.

mkdir -p "${CAV_RUNTIMES_DIR}"
cav_stage_runtime "${COUNCIL_BASE_URL}" "${new_bundle}" "$(printf '%s\n' "${parsed}" | sed '1d')"
case $? in
    0) : ;;
    1) finish_without_swap failed "the agent runtime could not be downloaded from Council or failed its sha256 check" "${new_bundle}" ;;
    2) finish_without_swap failed "the agent runtime could not be unpacked or built (see the updater's journal)" "${new_bundle}" ;;
    *) log "pre-swap smoke FAILED — the new runtime is discarded, live agent untouched"
       finish_without_swap failed "pre-swap smoke failed" "${new_bundle}" ;;
esac

prev_target="$(readlink -f "${CAV_CURRENT}" 2>/dev/null || true)"
if [ -z "${prev_target}" ] || [ ! -d "${prev_target}" ]; then
    log "current is missing/dangling (${prev_target:-none}) — refusing to swap without a rollback target"
    rm -rf "$(cav_runtime_path "${new_bundle}")"
    finish_without_swap failed "no valid rollback target (current runtime missing) — not swapping" "${new_bundle}"
fi
printf '%s\n' "${prev_target}" > "${CAV_PREVIOUS_FILE}"

swap_nanos="$(date +%s%N)"
cav_make_current "${new_bundle}"
log "restarting ${SERVICE} on bundle ${new_bundle}"
systemctl restart "${SERVICE}"

# ---- root-side units -------------------------------------------------------
#
# The runtime is not the whole toolkit. The reaper runs as root — it removes
# things the unprivileged agent cannot — and until now it shipped ONLY through
# install-council-agent.sh, which needs an enrolment JWT and a full apt pass. A
# VM therefore received root-side ops exactly once, at first install, and every
# later fix to them sat on the Council host doing nothing.
#
# This is the same base URL and the same root privileges the runtime install just
# used, so carrying them here costs one curl. Never fails the update: a stale
# reaper leaks disk, a failed update leaves the agent behind.
refresh_root_side_units() {
    local lib=/tmp/council-agent-reap-lib.sh
    if ! curl -fsSL --max-time 60 -o "${lib}" \
        "${COUNCIL_BASE_URL}/agent/council-agent-reap-lib.sh"; then
        log "could not fetch the reaper installer — root-side units left as they are"
        return 0
    fi
    # shellcheck source=/dev/null
    . "${lib}"
    while IFS= read -r line; do log "${line}"; done \
        < <(reap_install_units "${COUNCIL_BASE_URL}/agent" 2>&1)
    rm -f "${lib}"
    refresh_self
}

# Update the updater.
#
# Otherwise the mechanism that carries root-side fixes is itself frozen at
# whatever the last full install put there, and changing it means an enrolment
# JWT and an apt pass on every VM — the exact dead end this whole function
# exists to remove. These three files are the updater's own; nothing else is
# entitled to replace them, so it does it itself.
#
# `mv` and not `install`/`cp`: this script is running. GNU install truncates the
# destination in place, and bash reads its input lazily — the tail of the file
# would be replaced underneath the interpreter. A rename swaps the directory
# entry and leaves the open inode alone, so the running pass finishes on the old
# text and the next one starts on the new.
refresh_self() {
    local f tmp changed=0 self
    # Where this script actually IS, not where it is supposed to be. The first
    # version wrote to /usr/local/bin while the unit runs /usr/local/sbin, so the
    # "refresh" produced a second copy nobody executes and the real updater stayed
    # frozen — silently, because everything reported success. A path taken from
    # the running script cannot disagree with the one systemd launched.
    self="$(readlink -f "${BASH_SOURCE[0]}")"
    tmp="$(mktemp -d)" || return 0
    for f in council-agent-update.sh council-agent-update.service council-agent-update.path; do
        curl -fsSL --max-time 60 -o "${tmp}/${f}" "${COUNCIL_BASE_URL}/agent/${f}" \
            || { log "could not fetch ${f} — updater left as it is"; rm -rf "${tmp}"; return 0; }
    done
    if ! cmp -s "${tmp}/council-agent-update.sh" "${self}"; then
        # Same mode the installer used; a 0750 script must not come back 0755.
        chmod --reference="${self}" "${tmp}/council-agent-update.sh" 2>/dev/null \
            || chmod 0750 "${tmp}/council-agent-update.sh"
        mv -f "${tmp}/council-agent-update.sh" "${self}"
        changed=1
        log "updater refreshed at ${self} — the next update runs the new one"
    fi
    for f in council-agent-update.service council-agent-update.path; do
        if ! cmp -s "${tmp}/${f}" "/etc/systemd/system/${f}"; then
            chmod 0644 "${tmp}/${f}"
            mv -f "${tmp}/${f}" "/etc/systemd/system/${f}"
            changed=1
            log "refreshed ${f}"
        fi
    done
    rm -rf "${tmp}"
    [ "${changed}" -eq 1 ] && systemctl daemon-reload
    return 0
}

# ---- 8. health gate --------------------------------------------------------

wait_healthy "${new_bundle}" "${swap_nanos}"
gate=$?
if [ "${gate}" -eq 0 ]; then
    log "update succeeded: agent live on ${new_bundle}"
    refresh_root_side_units
    write_result succeeded "" "${new_bundle}"
    cav_prune_runtimes
    remove_request
    exit 0
fi
if [ "${gate}" -eq 2 ]; then
    # Auth/config rejection: the new runtime passed smoke (code is fine); the
    # agent is rejected by Council (revoked/expired JWT) or has bad config.
    # Rolling back to ``previous`` shares the same JWT/config and would NOT
    # help — stay on the new bundle and report a clear non-bundle failure.
    log "agent rejected by Council on ${new_bundle} (auth/config) — NOT rolling back; operator must re-enrol / fix config"
    write_result failed \
        "agent rejected by Council (check VM enrolment / JWT) — the toolkit itself installed fine" \
        "${new_bundle}"
    remove_request
    exit 0
fi

# ---- 9. auto-rollback (genuine bundle failure: gate timed out) -------------

log "health gate timed out on ${new_bundle} — rolling back"
# result bundle_id = the TARGETED (new) bundle per the AgentHello
# ``last_update_bundle_id`` contract; AgentHello.bundle_id reports the
# rolled-back-to ``previous`` automatically from the now-live runtime.
# Written BEFORE the restart inside rollback_to_previous: the restarted agent
# reads it when it connects, and that is how it reaches Council. A rollback that
# cannot complete overwrites it below.
write_result rolled_back "new bundle ${new_bundle} did not open a Council stream" "${new_bundle}"
if rollback_to_previous; then
    prev_bundle="$(cav_current_bundle_id)"
    log "rolled back to ${prev_bundle}"
    rm -rf "$(cav_runtime_path "${new_bundle}")"
    remove_request
    exit 0
fi

log "ROLLBACK FAILED — leaving current in place for boot-guard to recover"
write_result failed "update to ${new_bundle} failed and rollback could not complete" "${new_bundle}"
remove_request
exit 0
