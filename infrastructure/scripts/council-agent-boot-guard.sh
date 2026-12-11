#!/usr/bin/env bash
# council-agent-boot-guard.sh (T-VMU) — independent crash-loop backstop.
#
# Installed as the council-agent unit's root ExecStartPre (``+`` prefix).
# Runs before every (re)start of the agent.  Its job: if a bundle is in a
# crash loop and never confirms a live Council stream, revert ``current``
# to ``previous`` so the VM self-heals on systemd's own restart loop even
# if BOTH the updater and its ExecStopPost backstop are dead.  This is the
# last line of defence behind the updater's health gate and the
# ExecStopPost hook.
#
# Heuristic (conservative — must never revert a healthy agent):
#   * If a FRESH liveness marker confirms the current bundle, the bundle
#     is healthy → clear the fail ledger and let it start.
#   * Otherwise record a fail for the current bundle.  Only after
#     CAV_BOOT_FAIL_THRESHOLD unconfirmed starts of the SAME bundle within
#     CAV_BOOT_FAIL_WINDOW seconds — i.e. a sustained crash loop — and only
#     when a different ``previous`` runtime exists, revert to it.
#
# Always exits 0: a guard failure must never block the agent from starting.
set -uo pipefail

TAG="[council-agent-boot-guard]"
log() { printf '%s %s\n' "${TAG}" "$*" >&2; }

VENV_LIB="${VENV_LIB:-/usr/local/lib/council-agent/council-agent-venv-lib.sh}"
PYTHON="${PYTHON:-python3}"
THRESHOLD="${CAV_BOOT_FAIL_THRESHOLD:-3}"
WINDOW="${CAV_BOOT_FAIL_WINDOW:-120}"
FRESH_SECONDS="${CAV_BOOT_FRESH_SECONDS:-120}"

# shellcheck source=/dev/null
. "${VENV_LIB}" || exit 0

current_bundle="$(cav_current_bundle_id)"
[ -n "${current_bundle}" ] || exit 0
now="$(date +%s)"
mkdir -p "${CAV_HEALTH_DIR}" 2>/dev/null || true

# Is there a fresh liveness marker confirming the current bundle?
marker_fresh_for_current() {
    [ -r "${CAV_LIVENESS_FILE}" ] || return 1
    local mtime
    mtime="$(stat -c %Y "${CAV_LIVENESS_FILE}" 2>/dev/null || echo 0)"
    [ $(( now - mtime )) -le "${FRESH_SECONDS}" ] || return 1
    [ "$(cav_marker_bundle)" = "${current_bundle}" ]
}

if marker_fresh_for_current; then
    # Healthy — wipe the ledger so a future loop starts counting clean.
    : > "${CAV_BOOTFAILS_FILE}" 2>/dev/null || true
    exit 0
fi

# Auth/config rejection (exit 2 = config, 3 = Council rejected/revoked
# JWT) is NOT a bundle fault — reverting to ``previous`` shares the same
# JWT/config and can't fix it.  Don't count it as a crash-loop fail.
# (The unit's RestartPreventExitStatus=2 3 normally stops these from
# restarting at all; this is belt-and-suspenders.)
case "$(cav_exit_code)" in
    2 | 3)
        log "last agent exit was auth/config (not a bundle fault); not counting"
        exit 0
        ;;
esac

# Record an unconfirmed start for this bundle, prune old entries.
echo "${current_bundle} ${now}" >> "${CAV_BOOTFAILS_FILE}" 2>/dev/null || exit 0
ledger="$(awk -v b="${current_bundle}" -v now="${now}" -v w="${WINDOW}" \
    '$1==b && (now-$2)<=w {print}' "${CAV_BOOTFAILS_FILE}" 2>/dev/null)"
fails="$(printf '%s\n' "${ledger}" | grep -c . )"
# Keep the ledger from growing unbounded.
printf '%s\n' "${ledger}" > "${CAV_BOOTFAILS_FILE}" 2>/dev/null || true

if [ "${fails}" -lt "${THRESHOLD}" ]; then
    log "unconfirmed start ${fails}/${THRESHOLD} for ${current_bundle}; letting it start"
    exit 0
fi

prev="$(cat "${CAV_PREVIOUS_FILE}" 2>/dev/null || true)"
if [ -z "${prev}" ] || [ ! -d "${prev}" ]; then
    log "crash loop on ${current_bundle} but no previous runtime to revert to"
    exit 0
fi
prev_real="$(readlink -f "${prev}")"
cur_real="$(readlink -f "${CAV_CURRENT}" 2>/dev/null || true)"
if [ "${prev_real}" = "${cur_real}" ]; then
    exit 0
fi

log "crash loop on ${current_bundle} (${fails} fails) — reverting to ${prev}"
cav_point_current_at "${prev}" || exit 0
: > "${CAV_BOOTFAILS_FILE}" 2>/dev/null || true
prev_bundle="$(cav_current_bundle_id)"
# bundle_id = the bundle that FAILED (current_bundle) per the
# last_update_bundle_id contract; the live agent now reports prev_bundle.
cav_write_result rolled_back \
    "boot-guard reverted crash-looping bundle ${current_bundle}" "${current_bundle}"
# ExecStartPre runs as root before the (now reverted) agent starts; the
# unit will exec the previous runtime's council-agent.
exit 0
