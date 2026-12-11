#!/usr/bin/env bash
# council-agent-venv-lib.sh — shared blue/green runtime routines (T-VMU, RN-D25).
#
# Sourced by install-council-agent.sh (first install), council-agent-update.sh
# (remote update), the boot guard and the updater's rollback hook, so the runtime
# layout, the integrity check, the smoke test, the atomic swap and the rollback
# have a single source of truth. The install script fetches this file from the
# Council host and installs it to /usr/local/lib/council-agent/ before sourcing
# it; the root updater sources the installed copy.
#
# What is installed is one of two sources, whichever Council's manifest names:
#   * the host-runtime archive (host-runtime.tar.zst) — the same tree the Council
#     host's local agent runs: a standalone Python, the venv with council-agent,
#     claude, Node, codex, gemini and the browser tool. Nothing comes from the
#     internet (RN-D10). The venv inside was built for the absolute path
#     /opt/ai-council (shebangs, pyvenv.cfg), so that path is a link to the live one.
#   * without the archive (the open build), the pieces to build that tree here: the
#     agent's wheels and hashed requirements from Council, and the recipe that
#     fetches Python, the vendor CLIs and the browser from the network. The tree is
#     built in its runtimes/bundle-<id> directory and never moves, so the absolute
#     paths it records stay true behind the same links.
# Either way every file Council serves is checked against the manifest's sha256 and
# must come from /agent/.
#
# Blue/green layout (root-owned; the agent's sandbox keeps /opt read-only so only
# this privileged code ever writes here):
#
#   /opt/council-agent/
#     runtimes/bundle-<id>/            one unpacked archive (+ venv/BUNDLE_ID)
#     current -> runtimes/bundle-<id>  atomic symlink the live unit resolves
#   /opt/ai-council -> /opt/council-agent/current
#
# The cutover is a single rename(2) of ``current`` — atomic on POSIX, so a failed
# download or unpack never touches the running runtime. ``previous`` (recorded in
# the update dir) is the rollback target; it is never pruned while recorded.
#
# Functions return non-zero on failure; callers under ``set -e`` must guard with
# ``if`` / ``|| ...`` so they can drive rollback. No global shell options are set
# here (the sourcing script owns those).

# ---- Paths (overridable before sourcing for tests) -------------------------

CAV_PREFIX="${INSTALL_PREFIX:-/opt/council-agent}"
CAV_RUNTIMES_DIR="${CAV_PREFIX}/runtimes"
CAV_CURRENT="${CAV_PREFIX}/current"
# The path the archive's venv was built for: a link to ``current``.
CAV_RUNTIME_LINK="${CAV_RUNTIME_LINK:-/opt/ai-council}"
CAV_STATE_BASE="${CAV_STATE_BASE:-/var/lib/council-agent}"
CAV_UPDATE_DIR="${CAV_STATE_BASE}/update"
CAV_HEALTH_DIR="${CAV_STATE_BASE}/health"
CAV_REQUEST_FILE="${CAV_UPDATE_DIR}/request.json"
CAV_RESULT_FILE="${CAV_UPDATE_DIR}/result.json"
CAV_PREVIOUS_FILE="${CAV_UPDATE_DIR}/previous"
CAV_LIVENESS_FILE="${CAV_HEALTH_DIR}/connected.json"
# Agent-written exit marker {code, at_unix_nanos}.  Lets the updater +
# boot-guard tell an AUTH/CONFIG rejection (exit 2/3 — not the bundle's
# fault, a revert can't fix it) from a code crash (exit 1).
CAV_EXIT_FILE="${CAV_HEALTH_DIR}/last_exit.json"
CAV_BOOTFAILS_FILE="${CAV_HEALTH_DIR}/bootfails"
CAV_SERVICE_USER="${SERVICE_USER:-council-agent}"
CAV_SERVICE_GROUP="${SERVICE_GROUP:-council-agent}"
# A runtime download is half a gigabyte: bounded generously, and resumed by the
# caller's retry rather than restarted from nothing.
CAV_DOWNLOAD_SECONDS="${CAV_DOWNLOAD_SECONDS:-1800}"

cav_log() { printf '%s %s\n' "[council-agent-runtime]" "$*" >&2; }

# Any python3 reads JSON; the runtime's own interpreter is not on disk yet when
# the first manifest is parsed.
CAV_PYTHON="${CAV_PYTHON:-python3}"

# ---- Helpers ---------------------------------------------------------------

# Parse a bundle manifest (JSON on stdin) into the line format the installer and
# the updater consume:
#   line 1 : bundle_id
#   then one row per file to fetch: role<TAB>filename<TAB>sha256<TAB>url, either
#     runtime                          the archive, or
#     wheel... requirements recipe     the pieces to build it from the network.
# A manifest with neither — an older Council that served wheels for PyPI — is
# refused with the reason on stderr.
cav_parse_manifest() {
    # NB: ``python3 -c`` (program as arg) so the piped manifest stays on stdin.
    "${CAV_PYTHON}" -c '
import json, sys
try:
    m = json.load(sys.stdin)
    r, n = m.get("runtime"), m.get("from_network")
    if r:
        rows = [("runtime", r)]
    elif n:
        rows = [("wheel", w) for w in n["wheels"]]
        rows += [("requirements", n["requirements"]), ("recipe", n["recipe"])]
    else:
        sys.stderr.write(
            "manifest names no agent runtime: this Council serves neither host-runtime.tar.zst "
            "nor the pieces to build it (a release older than RN-D25)\n")
        sys.exit(1)
    print(m["bundle_id"])
    for role, f in rows:
        print("\t".join([role, f["filename"], f["sha256"], f["url"]]))
except SystemExit:
    raise
except Exception as exc:
    sys.stderr.write("manifest parse error: %s\n" % exc)
    sys.exit(1)
'
}

# Directory of the unpacked runtime for a given bundle id.
cav_runtime_path() { printf '%s/bundle-%s' "${CAV_RUNTIMES_DIR}" "$1"; }

# Bundle id the live ``current`` symlink resolves to (empty if none). The agent
# reads the same file as ``<sys.prefix>/BUNDLE_ID``.
cav_current_bundle_id() {
    cat "${CAV_CURRENT}/venv/BUNDLE_ID" 2>/dev/null || true
}

# Verify a file's sha256 against an expected hex digest.  0 = match.
cav_verify_sha256() {
    local file="$1" expected="$2" actual
    actual="$(sha256sum "${file}" 2>/dev/null | awk '{print $1}')"
    [ -n "${actual}" ] && [ "${actual}" = "${expected}" ]
}

# Download one file a manifest names from Council and verify it. The url must be
# one Council serves under /agent/ — the manifest is the only thing that names it,
# and a manifest that points elsewhere is refused rather than followed.
#   args: base_url filename sha256 url dest
cav_fetch_piece() {
    local base="$1" filename="$2" sha="$3" url="$4" dest="$5"
    case "${filename}" in
        */* | "" | .*) cav_log "refusing manifest filename: ${filename}"; return 1 ;;
    esac
    case "${url}" in
        /agent/*) : ;;
        *) cav_log "refusing manifest url: ${url}"; return 1 ;;
    esac
    cav_log "fetching ${filename} from ${base}${url}"
    if ! curl -fsSL --max-time "${CAV_DOWNLOAD_SECONDS}" -o "${dest}" "${base}${url}"; then
        cav_log "download failed: ${base}${url}"
        return 1
    fi
    if ! cav_verify_sha256 "${dest}" "${sha}"; then
        cav_log "INTEGRITY FAILURE: sha256 of ${filename} does not match the manifest"
        return 1
    fi
}

# --- Shared agent<->updater contract I/O (single source of truth so the ---
# --- updater + boot-guard + rollback hook can't drift) -------------------

# Write the agent-readable result.json (the update outcome echoed to
# Council on the next AgentHello).  Used by the updater AND both hooks.
#   args: status [error] [bundle_id]
cav_write_result() {
    local status="$1" error="${2:-}" bundle_id="${3:-}"
    mkdir -p "${CAV_UPDATE_DIR}"
    local tmp="${CAV_RESULT_FILE}.tmp.$$"
    STATUS="${status}" ERR="${error}" BID="${bundle_id}" "${CAV_PYTHON}" -c '
import json, os
print(json.dumps({"status": os.environ["STATUS"],
                  "error": os.environ["ERR"],
                  "bundle_id": os.environ["BID"]}))' > "${tmp}" 2>/dev/null \
        && mv -f "${tmp}" "${CAV_RESULT_FILE}"
}

# Read a field from a JSON marker file ("" if absent/malformed).
#   args: file field
cav_json_field() {
    local file="$1" field="$2"
    [ -r "${file}" ] || { printf ''; return; }
    JF_FILE="${file}" JF_KEY="${field}" "${CAV_PYTHON}" -c \
        'import json,os;print(json.load(open(os.environ["JF_FILE"])).get(os.environ["JF_KEY"],""))' \
        2>/dev/null || printf ''
}

# The bundle id reported by the live agent's stream-open liveness marker.
cav_marker_bundle() { cav_json_field "${CAV_LIVENESS_FILE}" bundle_id; }

# at_unix_nanos of the liveness marker (0 if absent) — precise freshness,
# vs coarse filesystem mtime which can't distinguish same-second writes.
cav_marker_nanos() { local v; v="$(cav_json_field "${CAV_LIVENESS_FILE}" at_unix_nanos)"; printf '%s' "${v:-0}"; }

# The agent's last process-exit code ("" if no marker), and its nanos.
cav_exit_code() { cav_json_field "${CAV_EXIT_FILE}" code; }
cav_exit_nanos() { local v; v="$(cav_json_field "${CAV_EXIT_FILE}" at_unix_nanos)"; printf '%s' "${v:-0}"; }

# True iff the agent's MOST RECENT exit (after ``since_nanos``) was an
# AUTH/CONFIG rejection (exit 2 = config, 3 = Council rejected/revoked
# JWT) — i.e. a failure the bundle code is NOT responsible for and that a
# revert/rollback cannot fix.  Used to suppress false rollbacks.
cav_exit_is_auth_reject() {
    local since_nanos="${1:-0}" code enanos
    code="$(cav_exit_code)"
    enanos="$(cav_exit_nanos)"
    [ -n "${code}" ] || return 1
    [ "${enanos}" -gt "${since_nanos}" ] 2>/dev/null || return 1
    [ "${code}" = "2" ] || [ "${code}" = "3" ]
}

# Unpack a verified runtime archive for ``bundle_id`` beside the live one. The
# archive holds opt/ai-council/<tree>; the tree lands in runtimes/bundle-<id>/.
# Writes the ``venv/BUNDLE_ID`` marker the agent and the smoke test read. Does
# NOT make it live.
#   args: bundle_id archive
cav_unpack_runtime() {
    local bundle_id="$1" archive="$2" target
    target="$(cav_runtime_path "${bundle_id}")"
    cav_log "unpacking ${archive} into ${target}"
    rm -rf "${target}"
    mkdir -p "${target}"
    if ! tar --zstd -xf "${archive}" -C "${target}" --strip-components=2 opt/ai-council; then
        cav_log "unpack failed (is zstd installed? 'tar --zstd' needs it)"
        rm -rf "${target}"
        return 1
    fi
    if [ ! -x "${target}/venv/bin/council-agent" ]; then
        cav_log "the archive carries no venv/bin/council-agent — not an agent runtime"
        rm -rf "${target}"
        return 1
    fi
    printf '%s\n' "${bundle_id}" > "${target}/venv/BUNDLE_ID"
}

# Smoke-test an unpacked-but-not-live runtime with its OWN interpreter: the
# shipped Python must start and import the agent's packages from the shipped venv.
# The venv's entry points cannot be run before the swap — their shebangs name
# /opt/ai-council, which still points at the live runtime — so the base
# interpreter is run directly with the new venv's site-packages. The standalone
# Python is relocatable, which is what makes that faithful. The health gate after
# the swap proves the rest: that the new code connects to Council.
# Output is captured and logged: the failure this gate exists to catch is almost
# always an import error, and the traceback names the missing module.
#   args: bundle_id
cav_smoke_runtime() {
    local bundle_id="$1" target py site out
    target="$(cav_runtime_path "${bundle_id}")"
    py="$(ls -d "${target}"/python/cpython-*/bin/python3 2>/dev/null | head -1)"
    site="$(ls -d "${target}"/venv/lib/python3*/site-packages 2>/dev/null | head -1)"
    if [ -z "${py}" ] || [ -z "${site}" ]; then
        cav_log "smoke: no shipped interpreter or venv in ${target}"
        return 1
    fi
    out="$(SITE="${site}" "${py}" -I -c '
import os, sys
sys.path.insert(0, os.environ["SITE"])
import council_agent, ai_council_proto, claude_bridge  # noqa: F401
print("ok")' 2>&1)" && return 0
    cav_log "smoke: the runtime's own Python could not import the agent; output follows"
    printf '%s\n' "${out}" | tail -n 20 | while IFS= read -r line; do
        cav_log "smoke|   ${line}"
    done
    return 1
}

# Build the runtime for ``bundle_id`` from the network, in its own runtimes/
# directory, out of the pieces Council served (already fetched and verified into
# ``src``): the recipe lays out Python, uv, the vendor CLIs and the browser; the
# venv gets the third-party requirements by hash and the agent's wheels without
# dependencies; chromium's system libraries come from the distribution, through the
# Playwright installer this runtime carries. Every step is checked here — this
# function does not rely on ``set -e``. Reaches the internet: called only for a
# manifest that names no archive. Does NOT make it live.
#   args: bundle_id src rows
# Install, from the distribution, every program the recipe's steps run that this
# machine lacks — the recipe names them with their packages (`recipe.sh --host-tools`).
# A clean Ubuntu image has no xz, and Node is an .xz tarball. Reaches the internet: called
# only on the way to building a runtime from the network.
#   args: recipe step...
cav_install_recipe_tools() {
    local recipe="$1" tool package listed missing=() packages=()
    shift
    listed="$(bash "${recipe}" --host-tools "$@")" \
        || { cav_log "the runtime recipe could not name the programs it needs"; return 1; }
    while read -r tool package; do
        [ -n "${tool}" ] || continue
        command -v "${tool}" >/dev/null 2>&1 && continue
        missing+=("${tool}")
        packages+=("${package}")
    done <<< "${listed}"
    [ "${#missing[@]}" -eq 0 ] && return 0
    cav_log "installing what the runtime recipe needs and this machine lacks: ${packages[*]}"
    DEBIAN_FRONTEND=noninteractive apt-get update -q \
        && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "${packages[@]}" \
        || { cav_log "could not install ${packages[*]} (for ${missing[*]}) from the distribution"; return 1; }
    for tool in "${missing[@]}"; do
        command -v "${tool}" >/dev/null 2>&1 \
            || { cav_log "${tool} is still missing after installing ${packages[*]}"; return 1; }
    done
    return 0
}

cav_build_runtime_from_network() {
    local bundle_id="$1" src="$2" rows="$3" target recipe="" requirements="" steps py role file rest
    target="$(cav_runtime_path "${bundle_id}")"
    while IFS=$'\t' read -r role file rest; do
        case "${role}" in
            recipe) recipe="${src}/${file}" ;;
            requirements) requirements="${src}/${file}" ;;
        esac
    done <<< "${rows}"
    [ -n "${recipe}" ] && [ -n "${requirements}" ] \
        || { cav_log "the manifest names no recipe or no requirements to build from"; return 1; }
    rm -rf "${target}"
    mkdir -p "${target}" "${src}/recipe" "${src}/scratch"
    tar -xzf "${recipe}" -C "${src}/recipe" \
        || { cav_log "the runtime recipe could not be unpacked"; return 1; }
    recipe="${src}/recipe/agent-runtime-recipe/recipe.sh"
    steps="$(bash "${recipe}" --steps)" || { cav_log "the runtime recipe names no steps"; return 1; }
    # shellcheck disable=SC2086  # one word per step, as the recipe printed them
    cav_install_recipe_tools "${recipe}" ${steps} || return 1
    cav_log "building the runtime from the network: $(printf '%s' "${steps}" | tr '\n' ' ')"
    # shellcheck disable=SC2086  # one word per step, as the recipe printed them
    UV_CACHE_DIR="${src}/scratch/uv-cache" bash "${recipe}" "${target}" ${steps} \
        || { cav_log "the runtime recipe failed (its own message above names the step and the cause)"; return 1; }
    py="$(ls -d "${target}"/python/cpython-*/bin/python3 2>/dev/null | head -1)"
    [ -n "${py}" ] || { cav_log "the runtime recipe left no Python under ${target}/python"; return 1; }
    UV_CACHE_DIR="${src}/scratch/uv-cache" "${target}/bin/uv" venv --no-config --python "${py}" "${target}/venv" \
        && UV_CACHE_DIR="${src}/scratch/uv-cache" "${target}/bin/uv" pip install --no-config \
            --python "${target}/venv/bin/python" --require-hashes -r "${requirements}" \
        && UV_CACHE_DIR="${src}/scratch/uv-cache" "${target}/bin/uv" pip install --no-config \
            --python "${target}/venv/bin/python" --no-deps "${src}"/*.whl \
        || { cav_log "the agent's packages could not be installed into ${target}/venv"; return 1; }
    [ -x "${target}/venv/bin/council-agent" ] \
        || { cav_log "the agent's wheels carry no council-agent entry point"; return 1; }
    DEBIAN_FRONTEND=noninteractive "${target}/node/bin/node" \
        "${target}/tools/node_modules/playwright-core/cli.js" install-deps chromium \
        || { cav_log "chromium's system libraries could not be installed"; return 1; }
    printf '%s\n' "${bundle_id}" > "${target}/venv/BUNDLE_ID"
}

# Make the runtime a manifest names ready beside the live one: fetch and verify
# every file it lists into runtimes/.incoming-<id>/, unpack the archive or build from
# the network pieces, smoke-test it with its own Python. The one routine the
# installer and the updater share. Leaves nothing behind on failure, and does NOT
# make it live.
#   args: base_url bundle_id rows   (rows: what cav_parse_manifest prints after line 1)
#   returns: 0 ready; 1 a file could not be fetched from Council or failed its
#            sha256; 2 it could not be unpacked or built; 3 it failed its smoke test
cav_stage_runtime() {
    local base="$1" bundle_id="$2" rows="$3" incoming role file sha url first rc=0
    incoming="${CAV_RUNTIMES_DIR}/.incoming-${bundle_id}"
    first="${rows%%$'\n'*}"
    rm -rf "${incoming}"
    mkdir -p "${incoming}"
    while IFS=$'\t' read -r role file sha url; do
        [ -n "${role}" ] || continue
        cav_fetch_piece "${base}" "${file}" "${sha}" "${url}" "${incoming}/${file}" || { rc=1; break; }
    done <<< "${rows}"
    if [ "${rc}" -eq 0 ]; then
        IFS=$'\t' read -r role file _ <<< "${first}"
        case "${role}" in
            runtime) cav_unpack_runtime "${bundle_id}" "${incoming}/${file}" || rc=2 ;;
            *)       cav_build_runtime_from_network "${bundle_id}" "${incoming}" "${rows}" || rc=2 ;;
        esac
    fi
    rm -rf "${incoming}"
    if [ "${rc}" -eq 0 ]; then
        cav_chown_prefix
        cav_smoke_runtime "${bundle_id}" || rc=3
    fi
    [ "${rc}" -eq 0 ] || rm -rf "$(cav_runtime_path "${bundle_id}")"
    return "${rc}"
}

# Atomically point ``current`` at a runtime directory and make sure the path the
# venv was built for leads there. The mv -T is a single rename(2): ``current`` is
# either the old target or the new one, never broken. A real directory at the
# runtime path — the Council host's own /opt/ai-council — is refused: this agent
# never replaces a tree it did not install.
#   args: runtime_dir
cav_point_current_at() {
    local target="$1"
    if [ -e "${CAV_RUNTIME_LINK}" ] && [ ! -L "${CAV_RUNTIME_LINK}" ]; then
        cav_log "${CAV_RUNTIME_LINK} is a real directory (a Council host's own runtime?) — refusing to replace it"
        return 1
    fi
    # ``current`` may itself be a leftover real directory from a botched
    # earlier run; mv -T over a non-symlink dir fails, so clear it.
    [ -L "${CAV_CURRENT}" ] || rm -rf "${CAV_CURRENT}"
    ln -sfn "${target}" "${CAV_CURRENT}.tmp"
    mv -T "${CAV_CURRENT}.tmp" "${CAV_CURRENT}"
    if [ "$(readlink "${CAV_RUNTIME_LINK}" 2>/dev/null)" != "${CAV_CURRENT}" ]; then
        ln -sfn "${CAV_CURRENT}" "${CAV_RUNTIME_LINK}.tmp"
        mv -T "${CAV_RUNTIME_LINK}.tmp" "${CAV_RUNTIME_LINK}"
    fi
    cav_log "current -> ${target}"
}

# Point ``current`` at the runtime for ``bundle_id``.
#   args: bundle_id
cav_make_current() { cav_point_current_at "$(cav_runtime_path "$1")"; }

# Make the whole prefix owned by the service group + world/group readable
# so the (non-root) agent can read+execute its runtime.  Root keeps write.
cav_chown_prefix() {
    chown -R "root:${CAV_SERVICE_GROUP}" "${CAV_PREFIX}" 2>/dev/null || true
    chmod -R a+rX "${CAV_PREFIX}" 2>/dev/null || true
}

# Remove runtimes other than ``current`` + ``previous``. Never prunes the live or
# the rollback target. What the layout before RN-D25 left — venvs/ built from
# PyPI and the .venv alias — goes too once nothing points at it.
cav_prune_runtimes() {
    local keep_current keep_previous d real
    keep_current="$(readlink -f "${CAV_CURRENT}" 2>/dev/null || true)"
    keep_previous="$(readlink -f "$(cat "${CAV_PREVIOUS_FILE}" 2>/dev/null || true)" 2>/dev/null || true)"
    for d in "${CAV_RUNTIMES_DIR}"/bundle-* "${CAV_PREFIX}"/venvs/bundle-*; do
        [ -d "${d}" ] || continue
        real="$(readlink -f "${d}")"
        if [ "${real}" = "${keep_current}" ] || [ "${real}" = "${keep_previous}" ]; then
            continue
        fi
        cav_log "pruning old runtime ${d}"
        rm -rf "${d}"
    done
    rmdir "${CAV_PREFIX}/venvs" 2>/dev/null || true
    [ -L "${CAV_PREFIX}/.venv" ] && rm -f "${CAV_PREFIX}/.venv"
    return 0
}
