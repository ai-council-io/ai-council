#!/usr/bin/env bash
# Stage what a developer VM installs from Council into infrastructure/agent-artifacts/,
# the directory the dev compose override mounts over the ui image's /agent/ — the
# shell counterpart of ui/Dockerfile's `agent-files` stage (both publish paths feed
# the same /agent/ surface, so they stage the same set the same way):
#
#   * host-runtime.tar.zst — the agent itself (RN-D25): the same archive the Council
#     host's local agent runs. Taken from the agent-runtime directory (default
#     infrastructure/agent-runtime/, override AI_COUNCIL_AGENT_RUNTIME_DIR), where
#     the release build puts it. Linked, not copied, when
#     the two directories share a filesystem — it is half a gigabyte.
#   * manifest.json — bundle_id and the runtime's sha256; emitted only when there
#     is a runtime to describe.
#   * council-agent-* — the root-side machinery (updater, boot guard, reaper).
#   * ai-council-hooks.tar.gz (+ .sha256) and ai-council-workspace-build.tar.gz.
#
# Local docker-compose only; a release bakes all of this into the ui image.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARTIFACT_DIR="${REPO_ROOT}/infrastructure/agent-artifacts"
RUNTIME_DIR="${AI_COUNCIL_AGENT_RUNTIME_DIR:-${REPO_ROOT}/infrastructure/agent-runtime}"
RUNTIME="host-runtime.tar.zst"

mkdir -p "${ARTIFACT_DIR}"
cd "${ARTIFACT_DIR}"
# Start from nothing, as the image's publish step does (`rm -f /out/*`): whatever
# an older layout left here (wheels, constraints.txt) would otherwise stay served.
# `*` skips hidden files, so the tracked .gitignore survives.
rm -f "${ARTIFACT_DIR}"/*

# T-VMU — stage the root-side machinery. MUST come before the manifest: these
# files are part of the bundle identity, so a manifest emitted first would not
# see a change to any of them and the VM would report itself already current.
# The whole family, never a list: the same names once lived here and twice in
# ui/Dockerfile, so a new agent-side unit had to be remembered in three places.
cp "${REPO_ROOT}"/infrastructure/scripts/council-agent-* "${ARTIFACT_DIR}/"

# What a VM installs, then its manifest. With the archive the VM takes the archive;
# without it (the open build) it builds the agent from the network out of the pieces
# _stage_agent_network_source.py stages — as the image's agent-files stage does.
if [[ -f "${RUNTIME_DIR}/${RUNTIME}" ]]; then
    ln -f "${RUNTIME_DIR}/${RUNTIME}" "${ARTIFACT_DIR}/${RUNTIME}" 2>/dev/null \
        || cp "${RUNTIME_DIR}/${RUNTIME}" "${ARTIFACT_DIR}/${RUNTIME}"
    # The Claude Code version the archive carries, which the manifest names — as the
    # image's agent-files stage does.
    if [[ -f "${RUNTIME_DIR}/claude-version.txt" ]]; then
        cp "${RUNTIME_DIR}/claude-version.txt" "${ARTIFACT_DIR}/claude-version.txt"
    fi
else
    echo "[stage-agent-files] no ${RUNTIME} in ${RUNTIME_DIR} — staging the agent's network source" >&2
    python3 "${REPO_ROOT}/scripts/_stage_agent_network_source.py" \
        --out "${ARTIFACT_DIR}" --repo-root "${REPO_ROOT}"
fi
python3 "${REPO_ROOT}/scripts/_emit_agent_manifest.py" \
    --artifact-dir "${ARTIFACT_DIR}" --repo-root "${REPO_ROOT}"

# AI Council hooks — staged as a tarball so install-council-agent.sh and the
# Profile → API Keys one-liner (scripts/install-hooks.sh, download mode) can
# fetch + extract it into ~/.claude/hooks/. Ships the hooks package; the telemetry
# hook is the program's since HK-3.1, so there is no second package beside it.
# Served at /agent/ai-council-hooks.tar.gz.
#
# install-hooks.sh and the table of hook registrations RIDE ALONG deliberately (AF-81), even
# though download-mode installs fetch the installer separately from /install-hooks.sh and the
# program carries the table built in. This archive's sha256 is the "version" the self-update
# compares against, and the REGISTRATIONS live in council-hooks/hook-registrations.json — not in
# any hook script. While the registrations were outside the archive, adding `async`, changing a
# timeout or a matcher,
# or registering an existing script on a new event moved nothing, so no
# download-mode install ever learned about it. Including the file here makes the
# digest mean "the complete definition of an install", which is what the field is
# named after. Deliberately NOT solved with a composite digest: the installer
# records the sha it computes from what it actually downloaded (install-hooks.sh
# line ~160), so a composite would need the same formula written twice and the
# two would drift. The extracted copy at ~/.claude/hooks/install-hooks.sh is
# unused by anything — nothing globs that directory (checked).
#
# --exclude keeps the digest a function of the SOURCE rather than of the machine
# that built it: this path tars the working tree, where any tool may leave a
# `__pycache__`, while the ui/Dockerfile path never sees one (.dockerignore). The
# archive carries no Python at all (test_the_archive_carries_no_python); the
# exclusion stays so a stray cache can never move the digest, the only update
# trigger a download-mode install gets. Both paths carry the same exclusion, and
# test_hooks_tarball_covers_registrations.py asserts it. Measured history:
# knowledge/note/177bbfedb06449359c65537e1f8d7b7f.
#
# The hook program rides along for every platform (HK-2), built by the recipe the ui image
# builds it with — ui/Dockerfile, stage council-hooks-builds — so both roads carry the same
# binaries. Into council-hooks/target/builds, the path the image's tar names too.
BUILDS_DIR="${REPO_ROOT}/council-hooks/target/builds"
rm -rf "${BUILDS_DIR}"
# no-security-refresh: the stage built here is FROM scratch and its builder FROM rust (Debian); neither ships as an image, and there is no apk layer to refresh
docker build -f "${REPO_ROOT}/ui/Dockerfile" --target council-hooks-builds \
    --output "type=local,dest=${BUILDS_DIR}" "${REPO_ROOT}"
tar czf "${ARTIFACT_DIR}/ai-council-hooks.tar.gz" \
    --exclude='__pycache__' --exclude='*.pyc' \
    -C "${REPO_ROOT}/scripts/hooks" ai-council-conventions \
    -C "${REPO_ROOT}/scripts" install-hooks.sh \
    -C "${REPO_ROOT}/council-hooks" hook-registrations.json \
    -C "${REPO_ROOT}/council-hooks/target/builds" ai-council-builds
sha256sum "${ARTIFACT_DIR}/ai-council-hooks.tar.gz" | cut -d' ' -f1 \
  > "${ARTIFACT_DIR}/ai-council-hooks.tar.gz.sha256"
echo "[stage-agent-files] staged ai-council-hooks.tar.gz ($(wc -c < "${ARTIFACT_DIR}/ai-council-hooks.tar.gz") bytes)"

# Model B — per-task workspace image build context, as a tarball that preserves
# the repo-relative paths the Dockerfile's COPY lines expect. install-council-
# agent.sh (when WORKSPACE_CONTAINER_MODE=sysbox) fetches + extracts it and runs
# ``docker build -f infrastructure/docker/workspace/Dockerfile <extracted>``.
# The discovery module is taken from the council_agent package (single source of
# truth — the same file the daemon imports). Served at
# /agent/ai-council-workspace-build.tar.gz.
WS_STAGE="$(mktemp -d)"
mkdir -p "${WS_STAGE}/infrastructure/docker/workspace" \
         "${WS_STAGE}/services/council-agent/src/council_agent"
# The whole directory: a hand-kept file list here and a second one in
# ui/Dockerfile is how a new workspace file ships missing (see the note there).
cp -a "${REPO_ROOT}/infrastructure/docker/workspace/." \
   "${WS_STAGE}/infrastructure/docker/workspace/"
cp "${REPO_ROOT}/services/council-agent/src/council_agent/workspace_discovery.py" \
   "${WS_STAGE}/services/council-agent/src/council_agent/workspace_discovery.py"
tar czf "${ARTIFACT_DIR}/ai-council-workspace-build.tar.gz" -C "${WS_STAGE}" .
rm -rf "${WS_STAGE}"
echo "[stage-agent-files] staged ai-council-workspace-build.tar.gz ($(wc -c < "${ARTIFACT_DIR}/ai-council-workspace-build.tar.gz") bytes)"

echo "[stage-agent-files] staged into ${ARTIFACT_DIR}:"
ls -l "${ARTIFACT_DIR}"
