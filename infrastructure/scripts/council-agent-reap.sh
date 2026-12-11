#!/usr/bin/env bash
# Do for the council-agent what it cannot do for itself, because it is unprivileged.
#
# Three jobs, same reason: each needs root.
#
#   1. sysbox per-container storage that no container owns any more.
#   2. stands Council ordered deleted whose removal failed on root-owned files.
#   3. the agent's own ~/.claude after a task container's root took it over —
#      which locks the agent out of its OWN login (2026-08-10).
#
# Job 3 runs FIRST: a broken login is breaking the product right now, while
# leaked storage is merely expensive.
#
# Each task stand is a sysbox container with its OWN dockerd, and that inner image
# store lives under /var/lib/sysbox/docker/<container-id>. Measured 2026-07-31 on a
# laptop VM: 26 GB there, of which 4.1 GB belonged to a directory with no container
# at all — not running, not stopped, gone. The disk hit 39/39 GB and a live task
# died with `no space left on device`.
#
# The council-agent cannot do this itself: /var/lib/sysbox is root-only, and
# `sudo -u council-agent ls` on it returns Permission denied. Hence a root unit,
# the same shape as the toolkit updater — the agent stays unprivileged.
#
# Reality is the oracle, never a list: a directory is an orphan when `docker ps -a`
# knows no container with that id. Nothing to keep in sync when stands change shape.
set -uo pipefail

SYSBOX_DIR="${SYSBOX_DIR:-/var/lib/sysbox/docker}"
WORK_DIR="${COUNCIL_AGENT_WORK_DIR:-/var/lib/council-agent/dev}"
# Overridable so the sweep can be tested against a fake /proc.
MOUNTINFO_ROOT="${MOUNTINFO_ROOT:-/proc}"
# Job 3 targets — overridable so the tests can aim them at a tmp dir instead of a
# real system user's home.
AGENT_USER="${AGENT_USER:-council-agent}"
CLAUDE_HOME="${CLAUDE_HOME:-/home/${AGENT_USER}/.claude}"

# ---------------------------------------------------------------------------
# Job 3: the agent's own home, taken over by a task container's root.
#
# 2026-08-10 on council-vm-laptop: every commit-message draft failed with
# `Not logged in · Please run /login` while the OAuth token was perfectly valid —
# expiring the next morning, refresh token present. The file was simply
#
#     -rw------- 1 root root  ~/.claude/.credentials.json
#
# and the service runs as council-agent, so `sudo -u council-agent cat` on it was
# Permission denied. 2635 entries under ~/.claude had drifted to root.
#
# Why it happens, and why the mount cannot simply be dropped: a task container's
# processes run as root INSIDE it, and ~/.claude is bind-mounted RW because the
# worker's OAuth refresh has to be visible to the host agent — mounting the
# DIRECTORY (not the single credentials file) is itself a load-bearing fix, since
# an atomic-rename refresh swaps the inode and a file mount would pin the old one.
# So the container legitimately writes there, and does so as root.
#
# This is the timer's remit exactly: chowning a root-owned file needs root, which
# is the one thing the agent does not have. It cannot fix its own login.
#
# Runs BEFORE the other jobs: an agent that cannot read its credentials is broken
# right now, whereas storage that leaks is merely expensive.
repair_agent_home() {
    [ -d "$CLAUDE_HOME" ] || return 0
    id "$AGENT_USER" >/dev/null 2>&1 || {
        echo "reap: no such user ${AGENT_USER} — leaving ${CLAUDE_HOME} alone" >&2
        return 0
    }

    # -xdev and `chown -h`, both load-bearing:
    #
    #   * a symlink under ~/.claude points wherever the CONTAINER's root chose to
    #     point it, so dereferencing one would hand chown an arbitrary path — a
    #     privilege-escalation primitive handed back to the process we are
    #     repairing after. `-h` changes the link, never its target.
    #   * -xdev keeps the walk on this filesystem, so a bind mount planted inside
    #     cannot lead the repair out of the home.
    #
    # Ownership only. Modes are left alone: 0600 on a credential file is correct,
    # and the failure was never the mode.
    local drifted
    drifted="$(find "$CLAUDE_HOME" -xdev ! -user "$AGENT_USER" -print 2>/dev/null | wc -l)"
    [ "$drifted" -gt 0 ] || return 0

    if find "$CLAUDE_HOME" -xdev ! -user "$AGENT_USER" \
            -exec chown -h "${AGENT_USER}:${AGENT_USER}" {} + 2>/dev/null; then
        echo "reap: restored ${drifted} entr(ies) under ${CLAUDE_HOME} to ${AGENT_USER}"
    else
        # Not fatal: the next pass tries again, and the other jobs still matter.
        echo "reap: could not restore ownership under ${CLAUDE_HOME}" >&2
    fi
}

repair_agent_home

# ---------------------------------------------------------------------------
# Job 2: stands Council condemned and the agent could not finish.
#
# A build running as root inside the stand leaves root-owned files in the
# worktree. `DeleteTask` then fails with EPERM, and no amount of retrying AS
# THE AGENT will ever succeed — it is not a transient failure, it is a
# privilege one. Before this, such a stand simply stayed on disk forever and
# came back as a live-looking task on the next agent restart.
#
# The agent records each one under <work_dir>/.condemned/<task_id>; this is the
# only process that can act on it. The marker is the instruction, the directory
# is the target, and the agent drops the marker once the directory is gone.
CONDEMNED_DIR="${WORK_DIR}/.condemned"
if [ -d "$CONDEMNED_DIR" ]; then
    for marker in "$CONDEMNED_DIR"/*; do
        [ -f "$marker" ] || continue
        task_id="$(basename "$marker")"
        # The agent validates task_id against a strict whitelist before it ever
        # becomes a path; re-check here because this runs as root and a marker
        # named ".." would otherwise aim rm -rf at the work dir itself.
        case "$task_id" in
            *[!A-Za-z0-9_-]*|"")
                echo "reap: ignoring malformed condemned marker ${task_id}" >&2
                continue
                ;;
        esac
        stand="${WORK_DIR}/task-${task_id}"
        # The task's private agent home is a SIBLING of the stand (ADR-084), and it is just as
        # root-owned: what the worker wrote as root inside the container landed there too, so the
        # unprivileged agent cannot remove it either. Job 2 removed only the stand, which left
        # the home on the disk with no task row anywhere to name it — and this timer is the only
        # process with the privilege to take it.
        home="${stand}.claude"
        if [ -d "$stand" ]; then
            size="$(du -sh "$stand" 2>/dev/null | cut -f1)"
            if rm -rf "$stand"; then
                echo "reap: reclaimed ${size} from condemned stand ${task_id}"
                # Leave the marker: the agent removes it once it sees the directory
                # gone, which keeps the "who finished it" bookkeeping in one place.
            else
                echo "reap: could not remove condemned stand ${stand}" >&2
            fi
        fi
        if [ -d "$home" ]; then
            home_size="$(du -sh "$home" 2>/dev/null | cut -f1)"
            if rm -rf "$home"; then
                echo "reap: reclaimed ${home_size} from condemned home ${task_id}"
            else
                echo "reap: could not remove condemned home ${home}" >&2
            fi
        fi
    done
fi

# ---------------------------------------------------------------------------
# Job 1: sysbox stores whose container is gone.
[ -d "$SYSBOX_DIR" ] || exit 0

# One listing, not one `docker inspect` per directory: on a busy host the
# inspect-per-entry version races container creation and can reap a stand that
# was born mid-sweep.
if ! ids="$(docker ps -a --no-trunc --format '{{.ID}}' 2>/dev/null)"; then
    echo "reap: docker is not answering — leaving everything alone" >&2
    exit 0
fi

mapfile -t known_ids <<<"$ids"

# Second oracle, independent of the listing and impossible to race: a store that
# is bind-mounted is in use, full stop. sysbox mounts <store>/<id> onto the
# container's /var/lib/docker before its dockerd starts and leaves it there for
# the container's whole life, so this holds across the ENTIRE window in which the
# docker listing could be missing, stale, or misread. Every mount namespace on
# the box is scanned, not just this process's.
#
# One oracle deciding an irreversible `rm -rf` is what made a single misread
# status catastrophic; this is the guard that makes the failure class
# unreachable rather than only fixing the arithmetic that reached it once.
mounted="$({ grep -ho "${SYSBOX_DIR}/[0-9a-f]\{12,\}" \
    "${MOUNTINFO_ROOT}"/*/mountinfo 2>/dev/null || true; } | sort -u)"

reaped=0
for path in "$SYSBOX_DIR"/*; do
    [ -d "$path" ] || continue
    id="$(basename "$path")"

    # Prefix match in BOTH directions and IN-PROCESS. Store dirs carry the full
    # 64-char id while a listing may abbreviate, so either can be the prefix.
    #
    # Never a pipeline: the test used to be
    #     printf '%s\n' "$ids" | grep -q "^${id}"
    # and `grep -q` exits on its FIRST match, which hands `printf` an EPIPE —
    # under `pipefail` that non-zero status becomes the pipeline's, so a MATCH
    # reads as a MISS.
    #
    # This is a scheduling RACE, not a buffer-size effect: if `grep` is scheduled
    # to match and exit before `printf`'s write lands, the write fails no matter
    # how small it is. Measured at ~2 inversions per 20 000 runs with a 4-id,
    # 260-byte listing — the exact shape this VM had. At 3 stores × 96 sweeps a
    # day that is roughly one false verdict per store per month, which is why it
    # lay dormant for weeks and then fired once.
    #
    # On 2026-08-10 it deleted the 4.3 GB inner image store of a LIVE task. The
    # container's /var/lib/docker became a mount whose source was gone (the
    # kernel marks it `//deleted`), its dockerd could no longer stage a single
    # layer, and the task was wedged mid-work.
    known=0
    for kid in "${known_ids[@]}"; do
        [ -n "$kid" ] || continue
        case "$id" in "$kid"*) known=1; break ;; esac
        case "$kid" in "$id"*) known=1; break ;; esac
    done
    [ "$known" -eq 1 ] && continue

    # `$mounted` holds full paths, one per line, so anchor on the whole line: an
    # unanchored test would let one id match inside a longer one.
    #
    # A store already reaped leaves `<store>/<id>//deleted` in mountinfo, which
    # normalises to exactly this path. Harmless — its directory is gone, so the
    # `-d` test above skipped it long before we get here.
    case $'\n'"${mounted}"$'\n' in
        *$'\n'"${SYSBOX_DIR}/${id}"$'\n'*)
            echo "reap: ${id:0:12} is mounted but unlisted by docker — leaving it alone" >&2
            continue
            ;;
    esac

    size="$(du -sh "$path" 2>/dev/null | cut -f1)"
    if rm -rf "$path"; then
        echo "reap: reclaimed ${size} from orphaned ${id:0:12}"
        reaped=$((reaped + 1))
    else
        echo "reap: could not remove ${path}" >&2
    fi
done
[ "$reaped" -gt 0 ] && echo "reap: reclaimed ${reaped} orphaned store(s)"
exit 0
