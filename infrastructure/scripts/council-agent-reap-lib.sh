# shellcheck shell=bash
# Installing the root-side reaper — one copy, two callers.
#
# The reaper is root-side ops, and root-side ops used to reach a VM only through
# install-council-agent.sh, which needs an enrolment JWT and does a full apt pass.
# In practice that means they reach a VM ONCE, at first install, and every later
# fix to them sits on the Council host doing nothing. A toolkit update — which
# runs as root, fetches from the same /agent/ base, and already exists — is the
# natural carrier, so the updater calls this too.
#
# Sourced by BOTH callers rather than copied into each, because a two-copy install
# routine is the same drift that already shipped a workspace image missing a unit
# it COPYs. Self-contained on purpose: no `retry`, no `log`, no `set -e`
# assumptions, since the two callers disagree about all three.

# Remove the unit this one replaced.
#
# The reaper was `council-agent-reap-sysbox` until it grew a second job (finishing
# stands Council condemned) and the name stopped being true. A rename leaves the
# OLD unit enabled on every VM already installed — still firing, still running its
# own copy of the script — so retiring it has to be automatic. Nobody remembers a
# one-off manual step, and a VM nobody touches keeps the stale timer forever.
reap_retire_superseded() {
    local old=council-agent-reap-sysbox
    [ -f "/etc/systemd/system/${old}.timer" ] || return 0
    systemctl disable --now "${old}.timer" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/${old}.timer" "/etc/systemd/system/${old}.service" \
          "/usr/local/sbin/${old}.sh" "/usr/local/bin/${old}.sh"
    systemctl daemon-reload
    echo "retired the superseded ${old} timer"
}

# Install/refresh the reaper script, its units and its timer.
#
# $1 — base URL of Council's /agent/ directory (no trailing slash).
#
# Always returns 0: a VM that cannot fetch the reaper is a VM that leaks disk,
# which is bad, but failing the caller would turn that into a failed toolkit
# update or a failed install, which is worse.
reap_install_units() {
    local base="$1" tmp
    tmp="$(mktemp -d)" || return 0
    # shellcheck disable=SC2064 — expand tmp now, not at trap time.
    trap "rm -rf '${tmp}'" RETURN

    local f
    for f in council-agent-reap.sh council-agent-reap.service council-agent-reap.timer; do
        if ! curl -fsSL --max-time 60 -o "${tmp}/${f}" "${base}/${f}"; then
            echo "WARNING: could not fetch ${f} — stand storage will accumulate" >&2
            return 0
        fi
    done

    # Everything fetched before anything is installed: a half-installed reaper
    # (new script, old unit) is harder to reason about than an untouched one.
    reap_retire_superseded
    # /usr/local/sbin at 0750, like every other privileged agent script
    # (boot guard, rollback hook, updater). An earlier draft used
    # /usr/local/bin and 0755 — off-convention, and world-readable for no
    # reason. Any stray copy from that draft goes here too.
    rm -f /usr/local/bin/council-agent-reap.sh
    install -m 0750 "${tmp}/council-agent-reap.sh" /usr/local/sbin/council-agent-reap.sh
    install -m 0644 "${tmp}/council-agent-reap.service" \
        /etc/systemd/system/council-agent-reap.service
    install -m 0644 "${tmp}/council-agent-reap.timer" \
        /etc/systemd/system/council-agent-reap.timer
    systemctl daemon-reload
    if systemctl enable --now council-agent-reap.timer >/dev/null 2>&1; then
        echo "stand storage reaper armed (every 15 min)"
    else
        echo "WARNING: could not arm the reaper timer" >&2
    fi
    return 0
}
