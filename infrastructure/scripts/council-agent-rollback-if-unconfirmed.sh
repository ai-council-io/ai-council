#!/usr/bin/env bash
# council-agent-rollback-if-unconfirmed.sh (T-VMU) — ExecStopPost backstop.
#
# Runs after council-agent-update.service's ExecStart finishes.  When the
# updater exited CLEANLY (the normal case — it runs its own health gate +
# rollback and always exits 0) this is a no-op.  It only acts when the
# updater itself was KILLED mid-update (timeout / OOM / signal), which
# could leave ``current`` pointed at an unconfirmed new bundle with no one
# left to roll it back.  In that case it gives the new agent a short grace
# to confirm a live stream, and reverts to ``previous`` if it can't.
set -uo pipefail

TAG="[council-agent-update:stoppost]"
log() { printf '%s %s\n' "${TAG}" "$*" >&2; }

VENV_LIB="${VENV_LIB:-/usr/local/lib/council-agent/council-agent-venv-lib.sh}"
PYTHON="${PYTHON:-python3}"
SERVICE="council-agent"
GRACE_SECONDS="${GRACE_SECONDS:-45}"

# shellcheck source=/dev/null
. "${VENV_LIB}" || exit 0

# Break any council-agent-update.path re-fire loop: the request file must
# be gone no matter WHICH branch we exit through.  The updater removes it
# on its own clean terminal paths, but a KILLED updater leaves it behind —
# which is exactly when this ExecStopPost hook runs.  A trap guarantees
# removal on every exit (the earlier per-branch ``rm`` only on the
# rollback path was the bug that let PathExists immediately re-trigger).
trap 'rm -f "${CAV_REQUEST_FILE}"' EXIT

# systemd sets SERVICE_RESULT / EXIT_STATUS for ExecStopPost.  A clean
# updater run (exit 0, result=success) already settled the state — trust
# it and do nothing (the trap still clears any stray request file).
if [ "${SERVICE_RESULT:-success}" = "success" ] && [ "${EXIT_STATUS:-0}" = "0" ]; then
    exit 0
fi
log "updater terminated abnormally (result=${SERVICE_RESULT:-?} status=${EXIT_STATUS:-?})"

current_bundle="$(cav_current_bundle_id)"
[ -n "${current_bundle}" ] || exit 0

# Grace window: maybe the agent just needs a moment to connect.
deadline=$(( $(date +%s) + GRACE_SECONDS ))
while [ "$(date +%s)" -lt "${deadline}" ]; do
    if systemctl is-active --quiet "${SERVICE}" \
        && [ "$(cav_marker_bundle)" = "${current_bundle}" ]; then
        log "current bundle ${current_bundle} confirmed live; no rollback needed"
        exit 0
    fi
    # If the agent has EXITED with an auth/config rejection (exit 2/3),
    # reverting to ``previous`` shares the same JWT/config and would not
    # help — report a clear non-bundle failure and leave the new bundle.
    if ! systemctl is-active --quiet "${SERVICE}"; then
        case "$(cav_exit_code)" in
            2 | 3)
                log "agent rejected by Council (auth/config) on ${current_bundle}; not reverting"
                cav_write_result failed \
                    "agent rejected by Council (check VM enrolment / JWT) after update" \
                    "${current_bundle}"
                exit 0
                ;;
        esac
    fi
    sleep 3
done

prev="$(cat "${CAV_PREVIOUS_FILE}" 2>/dev/null || true)"
if [ -z "${prev}" ] || [ ! -d "${prev}" ]; then
    log "current ${current_bundle} unconfirmed but no previous runtime to revert to"
    exit 0
fi
prev_real="$(readlink -f "${prev}")"
cur_real="$(readlink -f "${CAV_CURRENT}" 2>/dev/null || true)"
if [ "${prev_real}" = "${cur_real}" ]; then
    log "current already equals previous; nothing to revert"
    exit 0
fi

log "reverting unconfirmed ${current_bundle} -> ${prev}"
cav_point_current_at "${prev}" || exit 0
# bundle_id = the targeted/failed bundle (current_bundle) per the
# last_update_bundle_id contract; the live agent now reports the
# reverted-to previous from its own runtime. Written BEFORE the restart: the
# restarted agent reads it when it connects, and that is how it reaches Council.
cav_write_result rolled_back \
    "updater abended; reverted unconfirmed bundle ${current_bundle}" "${current_bundle}"
systemctl restart "${SERVICE}"
log "reverted (was ${current_bundle})"
